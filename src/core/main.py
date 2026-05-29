"""
cc-mini 主入口模块。

本模块实现了 cc-mini 的命令行交互式 REPL（Read-Eval-Print Loop），
包括用户输入解析、模型查询调度、工具调用展示、自动上下文压缩、
会话管理、伴侣（buddy）系统集成以及沙箱命令处理等核心功能。

主要组件：
- _SlashCommandCompleter: 斜杠命令自动补全器
- _bordered_prompt: 带边框的交互式输入提示
- _SpinnerManager: Rich 加载动画管理器
- run_query: 单轮对话执行入口
- main: 程序主入口函数
"""

from __future__ import annotations

import argparse
import base64
import mimetypes
import re
from subprocess import CompletedProcess
import sys
import time
import threading
from datetime import datetime
from pathlib import Path

from prompt_toolkit.application import Application as PTApp
from prompt_toolkit.application.current import get_app
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.layout import Layout
from prompt_toolkit.layout.containers import HSplit, Window, FloatContainer, Float
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.menus import CompletionsMenu
from rich.console import Console
from rich.live import Live
from rich.spinner import Spinner
from rich.text import Text

from core.sandbox.checker import DependencyCheck
from core.sandbox.config import SandboxConfig
from core.session import SessionMeta

from .config import load_app_config
from .coordinator import (
    current_session_mode,
    get_coordinator_system_prompt,
    get_coordinator_user_context,
    get_worker_system_prompt,
    is_coordinator_mode,
    match_session_mode,
    set_coordinator_mode,
)
from .context import build_system_prompt
from .cost_tracker import CostTracker
from .llm_engine import AbortedError, LLMEngine
from .session import SessionStore
from .compact import CompactService, estimate_tokens, should_compact
from .commands import parse_command, handle_command, CommandContext
from ._keylistener import EscListener
from .permissions import PermissionChecker
from .sandbox.config import load_sandbox_config
from .sandbox.manager import SandboxManager
from .tools.ask_user import AskUserQuestionTool
from .tools.agent import AgentTool, SendMessageTool, TaskStopTool
from .tools.bash import BashTool
from .tools.file_edit import FileEditTool
from .tools.file_read import FileReadTool
from .tools.file_write import FileWriteTool
from .tools.glob_tool import GlobTool
from .tools.grep_tool import GrepTool
from .worker_manager import WorkerManager
from .memory import (
    ensure_memory_dir,
    extract_memory_tags,
    append_to_daily_log,
    build_dream_prompt,
    should_auto_dream,
    try_acquire_lock,
    release_lock,
    record_consolidation,
)
from .skills import discover_skills, list_skills, build_skills_prompt_section
from .skills_bundled import register_bundled_skills

console = Console()
_HISTORY_FILE = Path.home() / ".cc_mini_history"

# Match claude-code-main: useDoublePress DOUBLE_PRESS_TIMEOUT_MS = 800
_DOUBLE_PRESS_TIMEOUT_MS = 0.8


# ---------------------------------------------------------------------------
# Slash command autocomplete — shows suggestions when user types "/"
# Matches claude-code-main's commandSuggestions.ts behavior
# ---------------------------------------------------------------------------

class _SlashCommandCompleter(Completer):
    """
    斜杠命令自动补全器。

    当用户输入以 "/" 开头时触发补全建议，包含内置命令和动态发现的 skill 命令。
    对应 claude-code-main 的 commandSuggestions.ts 行为。
    """

    # (name, description) — built-in + buddy
    BUILTIN_COMMANDS: list[tuple[str, str]] = [
        ('help',    'Show available commands'),
        ('compact', 'Compress conversation context'),
        ('resume',  'Resume a past session'),
        ('history', 'List saved sessions'),
        ('clear',   'Clear conversation, start new session'),
        ('cost',    'Show token usage and cost summary'),
        ('model',   'Show or switch model'),
        ('skills',  'List all available skills'),
        ('buddy',            'Companion pet — hatch, pet, stats, mute/unmute, ia'),
        ('buddy pet',        'Pet your companion'),
        ('buddy stats',      'Show companion stats'),
        ('buddy new',        'Hatch a new random companion'),
        ('buddy list',       'View all companions'),
        ('buddy select',     'Switch active companion (e.g. /buddy select 2)'),
        ('buddy mute',       'Mute companion reactions'),
        ('buddy unmute',     'Unmute companion reactions'),
        ('buddy ia',         'Idle Adventure — roguelike world exploration game'),
        ('exit',    'Exit the REPL'),
    ]

    def get_completions(self, document: Document, complete_event):
        """
        根据当前输入文本生成补全建议。

        Args:
            document: 当前输入文档对象，包含光标位置信息
            complete_event: 补全事件对象

        Returns:
            生成器，逐个 yield Completion 对象

        Example:
            >>> completer = _SlashCommandCompleter()
            >>> list(completer.get_completions(Document("/he"), None))
            [Completion('/help', ...)]
        """
        text = document.text_before_cursor.lstrip()
        if not text.startswith('/'):
            return

        # 提取 "/" 后面的查询字符串，用于匹配命令
        query = text[1:].lower()

        # Built-in commands
        for name, desc in self.BUILTIN_COMMANDS:
            if not query or name.startswith(query):
                yield Completion(
                    f'/{name}',
                    start_position=-len(text),
                    display=f'/{name}',
                    display_meta=desc,
                )

        # Dynamic skill commands
        try:
            from .skills import list_skills
            for skill in list_skills(user_invocable_only=True):
                # Skip if already covered by built-in commands
                if any(name == skill.name for name, _ in self.BUILTIN_COMMANDS):
                    continue
                if not query or skill.name.startswith(query):
                    yield Completion(
                        f'/{skill.name}',
                        start_position=-len(text),
                        display=f'/{skill.name}',
                        display_meta=skill.description[:40] if skill.description else 'skill',
                    )
        except Exception:
            pass


_slash_completer = _SlashCommandCompleter()


# ---------------------------------------------------------------------------
# Bordered input prompt — matches claude-code-main PromptInput.tsx
# borderStyle="round", borderLeft=false, borderRight=false
# Uses a custom prompt_toolkit Application so the bottom border sits
# directly below the input content (not at the screen bottom).
# ---------------------------------------------------------------------------

def _bordered_prompt(
    con: Console,
    history: FileHistory | None = None,
    completer: Completer | None = None,
    animator_toolbar=None,
    refresh_interval: float | None = None,
    terminal_mode_ref: list | None = None,
) -> str:
    """
    带边框的交互式输入提示框。

    使用 prompt_toolkit 构建一个自适应高度的输入框，支持语法高亮、自动补全、
    终端模式切换等功能。对应 claude-code-main 的 PromptInput.tsx。

    Args:
        con: Rich Console 实例，用于终端输出
        history: 文件历史记录对象，用于输入历史的上下翻页
        completer: 自动补全器
        animator_toolbar: 可选的底部工具栏动画回调函数
        refresh_interval: 界面刷新间隔（秒），用于动画
        terminal_mode_ref: 可变的 [bool] 列表，用于在按键回调中原地切换终端模式

    Returns:
        用户输入的文本字符串

    Raises:
        KeyboardInterrupt: 用户按下 Ctrl+C 时抛出
        EOFError: 用户在空缓冲区按下 Ctrl+D 时抛出

    Example:
        >>> text = _bordered_prompt(Console(), history=FileHistory("/tmp/h"))
    """
    import os

    if terminal_mode_ref is None:
        terminal_mode_ref = [False]

    def _is_terminal():
        return terminal_mode_ref[0]

    def _accept(b):
        """接受当前输入并退出应用。"""
        get_app().exit(result=b.text)
        return True  # 保留文本在缓冲区，以便最终渲染保留输入内容

    buf = Buffer(
        history=history,
        completer=completer,
        complete_while_typing=False,
        accept_handler=_accept,
    )

    def _trigger_completion_next_tick():
        """
        在下一个事件循环 tick 中调度补全启动。

        避免与 prompt_toolkit 内部在文本插入时同步触发的补全重置产生竞争条件。
        """
        import asyncio
        try:
            loop = asyncio.get_event_loop()
            loop.call_soon(lambda: buf.start_completion(select_first=False))
        except RuntimeError:
            pass

    def _on_text_changed(_buf):
        """当输入以 '/' 开头时触发补全弹窗。"""
        if _buf.text.lstrip().startswith('/'):
            _trigger_completion_next_tick()

    buf.on_text_changed += _on_text_changed

    def _top():
        """生成输入框顶部边框的格式化文本。"""
        try:
            w = os.get_terminal_size().columns
        except OSError:
            w = 80
        fill = "─" * max(0, w - 1)
        if _is_terminal():
            return [('bold fg:ansiyellow', f'╭{fill}')]
        return [('bold fg:ansicyan', f'╭{fill}')]

    def _bot():
        """生成输入框底部边框及提示信息的格式化文本。"""
        try:
            w = os.get_terminal_size().columns
        except OSError:
            w = 80
        if _is_terminal():
            hints = "─ TERMINAL MODE · ! to exit · Enter run "
            fill = "─" * max(0, w - 1 - len(hints))
            parts: list[tuple[str, str]] = [('fg:ansiyellow', f'╰{hints}{fill}')]
        else:
            hints = "─ Enter send · Alt+Enter newline · ! shell · / commands "
            fill = "─" * max(0, w - 1 - len(hints))
            parts: list[tuple[str, str]] = [('fg:ansicyan', f'╰{hints}{fill}')]

        # 如果有动画工具栏，附加到底部边框下方
        if animator_toolbar:
            extra = animator_toolbar()
            if extra:
                parts.append(('', '\n'))
                parts.extend(extra)
        return parts

    def _line_prefix(lineno, wrap_count):
        """第一行显示 '> ' 或 '$ ' 前缀，其余行用空格对齐。"""
        if lineno == 0 and wrap_count == 0:
            if _is_terminal():
                return [('bold fg:ansiyellow', '$ ')]
            return [('bold fg:ansicyan', '> ')]
        return [('', '  ')]

    body = HSplit([
        Window(FormattedTextControl(_top), height=1, dont_extend_height=True),
        Window(
            BufferControl(buffer=buf),
            get_line_prefix=_line_prefix,
            height=Dimension(min=1),
            dont_extend_height=True,
            wrap_lines=True,
        ),
        Window(FormattedTextControl(_bot), dont_extend_height=True),
    ])

    root = FloatContainer(
        content=body,
        floats=[
            Float(
                xcursor=True, ycursor=True,
                content=CompletionsMenu(max_height=8, scroll_offset=1),
            ),
        ],
    )

    kb = KeyBindings()
    

    """
    原来能正常工作是因为 @kb.add('!') 装饰器会把函数注册到 KeyBindings 内部的映射表中（按键 → 回调列表）。
    注册后，函数名就不再有意义了——prompt_toolkit 通过按键序列查找回调，不通过函数名。
    所以用 _ 不会冲突：每次赋值只是覆盖了局部变量 _，但装饰器已经拿到了函数引用。

    不过 _ 的缺点是调试时堆栈跟踪全显示 _，不好定位。现在已改为有意义的名称（handle_exclamation、handle_enter 等）， 方便调试和阅读。
    """
    @kb.add('!')
    def handle_exclamation(event: KeyPressEvent):
        """感叹号键：空输入时切换终端模式，非空时正常插入字符。"""
        if not buf.text:
            # Toggle terminal mode in-place, no submit
            terminal_mode_ref[0] = not terminal_mode_ref[0]
            event.app.invalidate()  # 强制刷新 UI 以切换颜色
        else:
            buf.insert_text('!')

    @kb.add('enter')
    def handle_enter(event: KeyPressEvent):
        """回车键：反斜杠续行时插入换行，否则提交输入。"""
        # Feature: backslash + Enter = newline continuation
        # Check at key-binding level to avoid buffer.reset() clearing text
        if buf.text.endswith('\\'):
            buf.delete_before_cursor(1)
            buf.insert_text('\n')
        else:
            buf.validate_and_handle()

    @kb.add('escape', 'enter')
    def handle_alt_enter(event: KeyPressEvent):
        """Alt+Enter：插入换行（多行输入）。"""
        buf.insert_text('\n')

    @kb.add('c-c')
    def handle_ctrl_c(event: KeyPressEvent):
        """Ctrl+C：抛出 KeyboardInterrupt 中断当前操作。"""
        event.app.exit(exception=KeyboardInterrupt())

    @kb.add('c-d')
    def handle_ctrl_d(event: KeyPressEvent):
        """Ctrl+D：空缓冲区时抛出 EOFError 退出 REPL。"""
        if not buf.text:
            event.app.exit(exception=EOFError())

    app = PTApp(
        layout=Layout(root),
        key_bindings=kb,
        full_screen=False,
        refresh_interval=refresh_interval,
    )
    app.layout.focus(buf)
    return app.run()


def _tool_preview(tool_name: str, tool_input: dict) -> str:
    """
    生成工具调用的简短预览文本。

    根据工具类型提取最关键的参数信息，用于在控制台显示工具调用进度。

    Args:
        tool_name: 工具名称，如 "Bash"、"Read"、"Edit" 等
        tool_input: 工具输入参数字典

    Returns:
        截断后的预览字符串，最长 80 个字符

    Example:
        >>> _tool_preview("Bash", {"command": "ls -la"})
        'ls -la'
        >>> _tool_preview("Read", {"file_path": "/very/long/path/to/file.py"})
        '/very/long/path/to/file.py'
    """
    if tool_name == "Bash":
        cmd = tool_input.get("command", "")
        return cmd[:80] + ("…" if len(cmd) > 80 else "")
    if tool_name in ("Read", "Edit", "Write"):
        fp = tool_input.get("file_path", "")
        return fp[-60:] if len(fp) > 60 else fp
    if tool_name in ("Glob", "Grep"):
        return tool_input.get("pattern", "")
    return ""


# 支持的图片文件扩展名集合
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
# 匹配 @path 格式的图片引用正则表达式
_IMG_PATH_RE = re.compile(r"@(\S+)")


def _parse_input(text: str) -> str | list:
    """
    解析用户输入，将 @path 格式的图片引用提取为内容块。

    支持在文本中通过 @/path/to/image.png 语法引用本地图片，
    图片会被 base64 编码后作为多模态内容块发送给模型。

    Args:
        text: 用户原始输入文本

    Returns:
        如果不包含图片引用，返回原始字符串；
        如果包含图片引用，返回内容块列表（含 image 和 text 类型块）

    Example:
        >>> _parse_input("hello world")
        'hello world'
        >>> _parse_input("分析这张图 @screenshot.png")
        [{"type": "image", "source": {...}}, {"type": "text", "text": "分析这张图"}]
    """
    matches = list(_IMG_PATH_RE.finditer(text))
    if not matches:
        return text

    image_blocks = []
    for m in matches:
        fpath = Path(m.group(1))
        # 检查文件扩展名是否为支持的图片格式
        if not fpath.suffix.lower() in _IMAGE_EXTS:
            continue
        if not fpath.exists():
            continue
        media_type = mimetypes.guess_type(str(fpath))[0] or "image/png"
        # 将图片文件读取并 base64 编码
        data = base64.standard_b64encode(fpath.read_bytes()).decode("ascii")
        image_blocks.append({
            "type": "image",
            "source": {"type": "base64", "media_type": media_type, "data": data},
        })

    if not image_blocks:
        return text

    # 从文本中移除 @path 令牌
    cleaned = _IMG_PATH_RE.sub("", text).strip()
    content: list[dict] = list(image_blocks)
    if cleaned:
        content.append({"type": "text", "text": cleaned})
    return content


class _SpinnerManager:
    """
    Rich Live 加载动画管理器。

    在等待 API 响应或工具执行时显示旋转加载指示器，
    对应 claude-code-main 的 spinner 行为。

    Example:
        >>> spinner = _SpinnerManager(Console())
        >>> spinner.start("Thinking...")
        >>> spinner.update("Running tool...")
        >>> spinner.stop()
    """

    def __init__(self, console: Console):
        """
        初始化 SpinnerManager。

        Args:
            console: Rich Console 实例，用于渲染动画
        """
        self._console = console
        self._live: Live | None = None
        self._spinner_text = "Thinking…"

    def start(self, text: str = "Thinking…"):
        """
        启动加载动画。

        Args:
            text: 动画旁边显示的提示文本
        """
        self._spinner_text = text
        self._live = Live(
            renderable=Spinner("dots", text=Text(self._spinner_text, style="dim")),
            console=self._console,
            refresh_per_second=12,
        )
        self._live.start()

    def update(self, text: str):
        """
        更新加载动画的提示文本。

        Args:
            text: 新的提示文本
        """
        self._spinner_text = text
        if self._live is not None:
            self._live.update(
                renderable=Spinner("dots", text=Text(self._spinner_text, style="dim"))
            )

    def stop(self):
        """停止并清除加载动画。"""
        if self._live is not None:
            # 先更新为空内容再停止，清除动画行
            self._live.update("")
            self._live.stop()
            self._live = None


def run_query(engine: LLMEngine, 
              user_input: str | list, 
              print_mode: bool,
              permissions: PermissionChecker | None = None) -> None:
    """
    执行单轮对话查询。

    调用 LLM → 收到 tool_use → 执行工具 → 结果回传 LLM → 再次调用 → ...
    直到 LLM 不再调用工具，循环结束

    核心的 run_query()（第 537 行）中的 agent 循环

    for event in engine.submit_user_query(user_input):   ← 进入 engine 的 agent 循环
        │
        ├─ event == "text"        → 流式打印文本到终端        （第 576 行）
        ├─ event == "waiting"     → 显示 spinner             （第 587 行）
        ├─ event == "tool_call"   → 打印工具调用预览          （第 593 行）
        ├─ event == "tool_result" → 打印工具执行结果          （第 601 行）
        ├─ event == "error"       → 打印错误                 （第 612 行）
        │
        └─ engine.submit_user_query 内部会自动循环：
            调用 LLM → 收到 tool_use → 执行工具 → 结果回传 LLM → 再次调用 → ...
            直到 LLM 不再调用工具，循环结束


    处理用户输入，通过 Engine 提交给模型，流式输出响应文本，
    并处理工具调用。支持通过 Ctrl+C 或 Esc 取消当前轮次。

    Args:
        engine: 对话引擎实例
        user_input: 用户输入文本或多模态内容块列表
        print_mode: 是否为纯文本打印模式（非交互式）
        permissions: 权限检查器，用于工具调用授权

    Example:
        >>> run_query(engine, "Hello", print_mode=False, permissions=checker)
    """
    esc_listener = EscListener(engine.abort)
    if permissions:
        permissions.set_esc_listener(esc_listener)

    spinner = _SpinnerManager(console)
    first_text = True
    streaming = False

    try:
        with esc_listener:
            spinner.start("Thinking…")

            for event in engine.submit_user_query(user_input):
                # 在流式输出期间检查 Esc 键取消， 就会终止任何进行中的llm任务
                if streaming and esc_listener.check_esc_nonblocking():
                    spinner.stop()
                    engine.cancel_turn()
                    console.print("\n[dim yellow]⏹ Turn cancelled (Esc)[/dim yellow]")
                    return

                if event[0] == "text":
                    if first_text:
                        spinner.stop()
                        esc_listener.pause()  # 文本输出时暂停 Esc 监听
                        streaming = True
                        first_text = False
                    if print_mode:
                        print(event[1], end="", flush=True)
                    else:
                        console.print(event[1], end="", markup=False)

                elif event[0] == "waiting":
                    # 模型正在准备工具调用
                    streaming = False
                    esc_listener.resume()
                    spinner.start("Preparing tool call…")

                elif event[0] == "tool_call":
                    spinner.stop()
                    streaming = False
                    esc_listener.pause() # 工具执行中，暂停 Esc 监听，避免误触取消整个回合
                    _, tool_name, tool_input = event
                    preview = _tool_preview(tool_name, tool_input)
                    console.print(f"\n[dim]↳ {tool_name}({preview}) …[/dim]") # [dim] 暗淡灰色

                elif event[0] == "tool_result":
                    _, tool_name, tool_input, result = event
                    status = "[red]✗[/red]" if result.is_error else "[green]✓[/green]"
                    console.print(f"[dim]  {status} done[/dim]")
                    if result.is_error:
                        console.print(f"  [red]{result.content[:300]}[/red]")
                    streaming = False
                    esc_listener.resume()  # 工具执行完毕，恢复 Esc 监听
                    spinner.start("Thinking…")
                    first_text = True

                elif event[0] == "error":
                    spinner.stop()
                    console.print(f"\n[bold red]{event[1]}[/bold red]")

            spinner.stop()
    except (AbortedError, KeyboardInterrupt):
        spinner.stop()
        # AbortedError 已经取消过了，只需对 KeyboardInterrupt 执行取消
        if not isinstance(sys.exc_info()[1], AbortedError):
            engine.cancel_turn()
        console.print("\n[dim yellow]⏹ Turn cancelled[/dim yellow]")
        return
    finally:
        spinner.stop()
        if permissions:
            permissions.set_esc_listener(None)

    if not print_mode:
        console.print()


def _run_dream(engine: LLMEngine, memory_dir: Path,
               permissions: PermissionChecker) -> None:
    """
    运行 dream 记忆整合任务。

    将当前消息快照保存，提交 dream prompt 让模型整合记忆，
    完成后恢复原有消息并更新系统提示词。

    操作步骤：
    保存当前对话消息 → saved_messages = list(engine.messages)
    清空消息列表 → engine.messages = []
    构建 dream prompt → build_dream_prompt(memory_dir) 生成记忆整合指令
    让 LLM 执行记忆整合 → run_query(engine, dream_prompt, ...) 在空上下文中跑一次 agent 循环，模型会读取/整理记忆文件
    恢复原消息 → engine.messages = saved_messages
    重建系统提示词 → 重新加载更新后的 MEMORY.md
    记录整合时间 → record_consolidation(memory_dir)
    本质上是一个"做梦"机制——暂停当前对话，让模型在独立的空上下文中整理跨会话记忆（KAIROS 记忆系统），完成后恢复原对话，并刷新系统提示词中的记忆索引。

    Args:
        engine: 对话引擎实例
        memory_dir: 记忆存储目录路径
        permissions: 权限检查器

    Example:
        >>> _run_dream(engine, Path("~/.cc_mini/memory"), permissions)
    """
    console.print("[dim]Starting dream consolidation…[/dim]")
    # 保存当前消息上下文，dream 完成后需要恢复
    saved_messages = list(engine.messages)
    engine.messages = []
    dream_prompt = build_dream_prompt(memory_dir)
    run_query(engine, dream_prompt, print_mode=False, permissions=permissions)
    engine.messages = saved_messages
    # 重建系统提示词以加载更新后的 MEMORY.md
    engine.system_prompt = build_system_prompt(memory_dir=memory_dir)
    record_consolidation(memory_dir)
    console.print("[dim]Dream consolidation complete. Memory index updated.[/dim]")


def main() -> None:
    """
    cc-mini 程序主入口函数。

    解析命令行参数，初始化引擎、沙箱、记忆系统、权限检查器等组件，
    然后根据运行模式进入非交互式单次查询或交互式 REPL 循环。

    Example:
        >>> main()  # 通常由命令行 `cc-mini` 调用
    """
    parser = argparse.ArgumentParser(prog="cc-mini",
                                     description="Minimal Python Claude Code")
    parser.add_argument("prompt", nargs="?", help="Prompt to send (optional)")
    parser.add_argument("-p", "--print", action="store_true",
                        help="Non-interactive: print response and exit")
    parser.add_argument("--auto-approve", action="store_true",
                        help="Auto-approve all tool permissions (dangerous)")
    parser.add_argument("--config", help="Path to a TOML config file")
    parser.add_argument("--provider", choices=("anthropic", "openai"),
                        help="API provider / wire format")
    parser.add_argument("--api-key", help="API key for the selected provider")
    parser.add_argument("--base-url", help="Custom API base URL for the selected provider")
    parser.add_argument("--model", help="Model name, e.g. claude-sonnet-4")
    parser.add_argument("--max-tokens", type=int,
                        help="Maximum output tokens for each model response")
    parser.add_argument("--effort", choices=("low", "medium", "high"),
                        help="Optional reasoning effort for supported OpenAI models")
    parser.add_argument("--buddy-model",
                        help="Override the model used by buddy / companion side-features")
    parser.add_argument("--resume", metavar="SESSION",
                        help="Resume a previous session (id or index)")
    parser.add_argument("--memory-dir", help="Override memory directory path")
    parser.add_argument("--no-auto-dream", action="store_true",
                        help="Disable automatic dream consolidation")
    parser.add_argument("--dream-interval", type=float,
                        help="Hours between auto-dream runs (default: 24)")
    parser.add_argument("--dream-min-sessions", type=int,
                        help="Minimum new sessions before auto-dream triggers (default: 5)")
    parser.add_argument("--coordinator", action="store_true",
                        help="Enable coordinator mode with background workers")
    args = parser.parse_args()

    try:
        app_config = load_app_config(args)
    except ValueError as exc:
        parser.error(str(exc))

    # 沙箱初始化
    sandbox_config: SandboxConfig = load_sandbox_config(app_config.config_paths)
    sandbox_mgr = SandboxManager(config=sandbox_config)

    # 记忆系统初始化
    memory_dir = app_config.memory_dir
    ensure_memory_dir(memory_dir)
    session_id = datetime.now().strftime("%Y%m%d-%H%M%S")

    # 技能系统初始化 — 注册内置技能 + 发现项目/用户技能
    register_bundled_skills()
    cwd = str(Path.cwd())
    discover_skills(cwd)
    skills_section = build_skills_prompt_section()

    if args.coordinator:
        set_coordinator_mode(True)

    def _build_base_tools() -> list:
        """构建基础工具列表（不含协调器专用工具）。"""
        return [
            FileReadTool(), 
            GlobTool(), 
            GrepTool(),
            FileEditTool(), 
            FileWriteTool(),
            BashTool(sandbox_manager=sandbox_mgr),
        ]

    worker_tool_names = [tool.name for tool in _build_base_tools()]

    def _build_system_prompt_for_mode(coordinator_enabled: bool) -> str:
        """
        根据当前模式构建系统提示词。

        Args:
            coordinator_enabled: 是否启用协调器模式

        Returns:
            完整的系统提示词字符串
        """
        prompt: str = build_system_prompt(cwd=cwd, memory_dir=memory_dir)
        if skills_section:
            prompt += "\n\n" + skills_section
        if coordinator_enabled:
            extra: dict[str, str] = get_coordinator_user_context(worker_tool_names)
            worker_context: str | None = extra.get("workerToolsContext")
            if worker_context:
                prompt += "\n\n# Coordinator Context\n" + worker_context
            prompt += "\n\n" + get_coordinator_system_prompt()
        return prompt

    permissions = PermissionChecker( auto_approve=args.auto_approve, sandbox_manager=sandbox_mgr,)

    def _build_worker_engine() -> LLMEngine:
        """为后台 worker 构建独立的 Engine 实例（自动审批权限）。"""
        worker_permissions = PermissionChecker(
            auto_approve=True,
            sandbox_manager=sandbox_mgr,
        )
        worker_prompt = build_system_prompt(cwd=cwd, memory_dir=memory_dir)
        if skills_section:
            worker_prompt += "\n\n" + skills_section
        worker_prompt += "\n\n" + get_worker_system_prompt()
        return LLMEngine(
            tools=_build_base_tools(),
            system_prompt=worker_prompt,
            permission_checker=worker_permissions,
            provider=app_config.provider,
            api_key=app_config.api_key,
            base_url=app_config.base_url,
            model=app_config.model,
            max_tokens=app_config.max_tokens,
            effort=app_config.effort,
        )

    # worker_manager 负责协调器模式下的后台任务调度和工具调用，内部使用独立的 LLMEngine 实例执行任务，权限自动批准以避免交互式审批干扰主会话
    worker_manager = WorkerManager(build_worker_engine_fn=_build_worker_engine)

    def _build_tools_for_mode(coordinator_enabled: bool) -> list:
        """
        根据模式构建完整工具列表。

        Args:
            coordinator_enabled: 是否启用协调器模式（额外添加 Agent 相关工具）

        Returns:
            工具实例列表
        """
        tools = _build_base_tools()
        tools.append(AskUserQuestionTool())
        if coordinator_enabled:
            tools.extend([
                AgentTool(worker_manager),
                SendMessageTool(worker_manager),
                TaskStopTool(worker_manager),
            ])
        return tools

    coordinator_enabled = is_coordinator_mode()

    # 会话与上下文压缩服务初始化
    cost_tracker = CostTracker()
    session_store: SessionStore | None = None
    if not args.print:
        session_store = SessionStore(
            cwd=cwd,
            model=app_config.model,
            mode=current_session_mode(),
        )

    llm_engine = LLMEngine(
        tools=_build_tools_for_mode(coordinator_enabled=coordinator_enabled),
        system_prompt=_build_system_prompt_for_mode(coordinator_enabled=coordinator_enabled),
        permission_checker=permissions,
        provider=app_config.provider,
        api_key=app_config.api_key,
        base_url=app_config.base_url,
        model=app_config.model,
        max_tokens=app_config.max_tokens,
        effort=app_config.effort,
        session_store=session_store,
        cost_tracker=cost_tracker,
    )
    compact_service = CompactService(
        client=llm_engine._client,
        model=app_config.model,
        effort=app_config.effort,
    )

    def _apply_session_mode(session_mode: str | None) -> str | None:
        """
        应用会话模式变更，更新工具集和系统提示词。

        Args:
            session_mode: 目标会话模式字符串

        Returns:
            模式切换警告信息（如有），否则返回 None
        """
        warning = match_session_mode(session_mode)
        enabled = is_coordinator_mode()
        llm_engine.set_tools(_build_tools_for_mode(enabled))
        llm_engine.system_prompt = _build_system_prompt_for_mode(enabled)
        if session_store is not None:
            session_store.mode = current_session_mode()
        return warning

    # 处理 --resume 参数：恢复之前的会话
    if args.resume and session_store is not None:
        sessions: list[SessionMeta] = SessionStore.list_sessions(cwd)
        target = None
        try:
            # 尝试按数字索引查找
            idx = int(args.resume) - 1
            if 0 <= idx < len(sessions):
                target: SessionMeta = sessions[idx]
        except ValueError:
            # 按会话 ID 前缀模糊匹配
            needle = args.resume.lower()
            for m in sessions:
                if m.session_id.lower().startswith(needle):
                    target = m
                    break
        if target:
            meta, msgs = SessionStore.load_session(target.session_id, cwd)
            if msgs:
                warning = _apply_session_mode(meta.mode if meta is not None else None)
                llm_engine.set_messages(msgs)
                session_store = SessionStore(
                    cwd=cwd,
                    model=app_config.model,
                    session_id=target.session_id,
                    mode=current_session_mode(),
                )
                llm_engine.set_session_store(session_store)
                console.print(f"[green]✓[/green] Resumed: {target.title[:50]}  "
                              f"({len(msgs)} messages)")
                if warning:
                    console.print(f"[yellow]{warning}[/yellow]")
        else:
            console.print(f"[red]Session not found: {args.resume}[/red]")

    # 非交互式 / 管道模式处理
    if args.print or args.prompt:
        prompt_text = args.prompt or sys.stdin.read()
        run_query(llm_engine, _parse_input(prompt_text), print_mode=args.print, permissions=permissions)
        if worker_manager.has_running_tasks():
            console.print(
                "\n[dim]Background workers are still running. Use interactive mode "
                "to receive coordinator task notifications.[/dim]"
            )
        if cost_tracker.total_cost_usd > 0:
            console.print(f"\n[dim]{cost_tracker.format_cost()}[/dim]")
        return

    # 交互式 REPL 模式
    config_note = (
        f"[dim]{app_config.provider}:{app_config.model} · "
        f"max_tokens={app_config.max_tokens}[/dim]"
    )
    if is_coordinator_mode():
        config_note += " [dim yellow]· coordinator[/dim yellow]"
    session_note = f"[dim]session {session_store.session_id[:8]}[/dim]" if session_store else ""
    console.print("[bold cyan]cc-mini[/bold cyan]  "
                  f"{config_note}  {session_note}")
    console.print('[dim]Esc or Ctrl+C to cancel, Ctrl+C twice to exit[/dim]')

    _file_history = FileHistory(str(_HISTORY_FILE))
    # 跟踪上次 Ctrl+C 时间，实现双击退出（对应 useDoublePress）
    last_ctrlc_time = 0.0
    # 终端模式状态 — 通过 "!" 按键绑定切换的共享可变引用
    _terminal_mode_ref = [False]

    def _run_shell(cmd: str) -> None:
        """
        执行 shell 命令并打印输出。

        比如输入!ls时调用，cmd 就是 "ls"。

        Args:
            cmd: 要执行的 shell 命令字符串
        """
        import subprocess
        console.print(f"[dim]$ {cmd}[/dim]")
        try:
            result: CompletedProcess[str] = subprocess.run(
                cmd, shell=True, text=True,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
            if result.stdout:
                console.print(result.stdout, end="", markup=False)
            if result.returncode != 0:
                console.print(f"[red][exit {result.returncode}][/red]")
        except Exception as exc:
            console.print(f"[red]Error: {exc}[/red]")
    # end of _run_shell()

    # 伴侣动画器 — 驱动底部工具栏的实时闲置动画
    # 对应 CompanionSprite.tsx 基于 tick 的动画系统
    animator = None
    try:
        from .buddy.companion import get_companion
        from .buddy.storage import load_companion_muted
        from .buddy.animator import CompanionAnimator
        if not load_companion_muted():
            comp = get_companion()
            if comp:
                animator = CompanionAnimator(comp)
    except Exception:
        pass

    def _set_reaction(text: str, print_to_terminal: bool = False) -> None:
        """
        观察者回调 — 将伴侣反应传递到动画器的工具栏气泡中。

        对于普通模式（回应 Claude 输出）：仅在工具栏气泡中显示。
        对于直接对话模式：同时打印到终端滚动历史。

        Args:
            text: 伴侣的反应文本
            print_to_terminal: 是否同时打印到终端
        """
        if animator:
            animator.set_reaction(text)
        if print_to_terminal:
            try:
                from .buddy.companion import get_companion
                from .buddy.types import RARITY_COLORS
                from .buddy.sprites import render_face
                from .buddy.types import CompanionBones
                comp = get_companion()
                if comp:
                    color = RARITY_COLORS.get(comp.rarity, 'dim')
                    bones = CompanionBones(
                        rarity=comp.rarity, species=comp.species,
                        eye=comp.eye, hat=comp.hat, shiny=comp.shiny, stats=comp.stats,
                    )
                    face = render_face(bones)
                    console.print(f'\n[{color}]{face} {comp.name}:[/{color}] [{color} italic]{text}[/{color} italic]')
            except Exception:
                pass
    # end of _set_reaction()

    def _get_all_worker_notifications() -> None:
        """排空 worker 通知队列，将每条通知作为新的查询提交给引擎。
        本质是一个轮询模式——主循环在每次迭代开头清空通知队列，把 worker 结果喂给协调者处理。

        当前设计是轮询模式——每次 REPL 循环顶部检查一次队列。效率分析：

        当前方案没有问题，因为：

        REPL 主循环本身会阻塞在等待用户输入上（prompt_toolkit 的 prompt()）
        只有用户按回车提交后，才会 drain 一次通知
        get_nowait() 是 O(1) 操作，不消耗 CPU

        潜在不足：
        worker 完成到通知被处理之间有延迟——必须等用户下一次输入才触发
        如果用户长时间不输入，worker 结果就一直积压

        更优的设计：

        事件驱动 + prompt_toolkit 的异步输入：用 asyncio 或 prompt_toolkit 的 input_hook，在用户输入等待期间监听队列，有通知立即打断输入状态并处理

        fd 通知管道：创建一个 os.pipe()，worker 完成时写一个字节，主线程用 select() 同时监听 stdin 和 pipe fd，哪个先就绪就处理哪个

        回调注入：worker 完成时直接通过 prompt_toolkit 的 app.invalidate() 触发 UI 刷新，在刷新回调中处理通知

        不过对于 CLI 智能体来说，当前方案已经足够实用——用户在协调器模式下通常会频繁交互，延迟感知不大。如果要做到"worker 完成立即打印通知"，方案 2 最简洁。
        """
        if not is_coordinator_mode():
            return
        while True:
            notifications = worker_manager.get_all_notifications()
            # 没有通知时，退出循环
            if not notifications:
                return
            # 处理消息
            for notification in notifications:
                console.print("\n[dim]Worker update received.[/dim]")
                run_query(llm_engine, notification, print_mode=False, permissions=permissions)
    # end of _drain_worker_notifications()

    """
    主循环结构（REPL）

    第 1038 行: while True:                        ← 主循环开始
    │
    ├─ 第 1039 行: _get_all_worker_notifications()    ← ① 处理后台 worker 通知
    │
    ├─ 第 1059 行: user_input = _bordered_prompt()  ← ② 接收用户输入（阻塞等待）
    │
    ├─ 第 1090-1158 行: 各种前置处理                ← ③ 斜杠命令/shell/退出等分流
    │
    ├─ 第 1160 行: should_compact() ...             ← ④ 自动压缩上下文（如果接近 token 上限）
    │
    ├─ 第 1200 行: run_query(engine, ...)           ← ⑤ 核心：提交给 LLM 并处理
    │
    ├─ 第 1202 行: _get_all_worker_notifications()    ← ⑥ 再次检查 worker 通知
    │
    ├─ 第 1237 行: extract_memory_tags(...)         ← ⑦ 提取记忆标签
    │
    └─ 回到 while True 顶部


    核心的 run_query()（第 537 行）中的 agent 循环
    第 568 行: for event in engine.submit(user_input):   ← 进入 engine 的 agent 循环
    │
    ├─ event == "text"        → 流式打印文本到终端        （第 576 行）
    ├─ event == "waiting"     → 显示 spinner             （第 587 行）
    ├─ event == "tool_call"   → 打印工具调用预览          （第 593 行）
    ├─ event == "tool_result" → 打印工具执行结果          （第 601 行）
    ├─ event == "error"       → 打印错误                 （第 612 行）
    │
    └─ engine.submit 内部会自动循环：
        调用 LLM → 收到 tool_use → 执行工具 → 结果回传 LLM → 再次调用 → ...
        直到 LLM 不再调用工具，循环结束

    一句话总结：主循环在第 1038 行的 while True，接收输入在第 1059 行，真正请求大模型+工具循环在第 1200 行的 run_query → 内部 engine.submit() 是完整的 agentic 循环（LLM ↔ 工具反复执行直到任务完成）。
    
    """

    while True:
        _get_all_worker_notifications()

        # 每次提示前启动/重启动画器（捕获新孵化的伴侣）
        if animator is None:
            try:
                from .buddy.companion import get_companion
                from .buddy.storage import load_companion_muted
                from .buddy.animator import CompanionAnimator
                if not load_companion_muted():
                    comp = get_companion()
                    if comp:
                        animator = CompanionAnimator(comp)
            except Exception:
                pass

        try:
            if animator:
                animator.start()
            console.print()
            _terminal_mode_ref[0] = False  # 每次输入前重置为聊天模式
            user_input = _bordered_prompt(
                console,
                history=_file_history,
                completer=_slash_completer,
                animator_toolbar=animator.toolbar_text if animator else None,
                refresh_interval=0.5 if animator else None,
                terminal_mode_ref=_terminal_mode_ref,
            ).strip()
        except KeyboardInterrupt:
            now = time.monotonic()
            # 双击 Ctrl+C 退出判定（800ms 内）
            if now - last_ctrlc_time <= _DOUBLE_PRESS_TIMEOUT_MS:
                if animator:
                    animator.stop()
                console.print("\n[dim]Goodbye.[/dim]")
                break
            last_ctrlc_time = now
            console.print("\n[dim yellow]Press Ctrl+C again to exit[/dim yellow]")
            continue
        except EOFError:
            if animator:
                animator.stop()
            console.print("\n[dim]Goodbye.[/dim]")
            break
        finally:
            if animator:
                animator.stop()

        # 正常输入时重置双击计时器
        last_ctrlc_time = 0.0

        if not user_input:
            continue

        # ---------------------------------------------------------------------------
        # Terminal mode — "!" key toggles mode in-place (no submit needed).
        # In terminal mode every submitted input is a shell command.
        # Outside terminal mode "!cmd" runs a one-off shell command.
        # ---------------------------------------------------------------------------
        if _terminal_mode_ref[0]:
            _run_shell(user_input)
            continue

        if user_input.startswith("!") and len(user_input) > 1:
            _run_shell(user_input[1:].lstrip())
            continue
        if user_input.lower() in ("exit", "quit", "/exit", "/quit"):
            console.print("[dim]Goodbye.[/dim]")
            break
        if user_input.startswith("/sandbox"):
            _handle_sandbox_command(user_input, sandbox_mgr, console)
            continue

        # 斜杠命令处理（会话、压缩、帮助等）, 如：/memory, /model, /session, /compact, /help 等
        cmd = parse_command(user_input)
        if cmd is not None:
            cmd_name, cmd_args = cmd
            if cmd_name in ("exit", "quit"):
                console.print("[dim]Goodbye.[/dim]")
                break
            # /buddy is handled separately (companion pet)
            if cmd_name == "buddy":
                from .buddy.commands import handle_buddy_command
                handle_buddy_command(
                    cmd_args,
                    llm_engine._client,
                    console,
                    app_config.buddy_model or app_config.model,
                )
                # 刷新动画器以捕获刚孵化的伴侣
                try:
                    from .buddy.companion import get_companion
                    from .buddy.animator import CompanionAnimator
                    comp = get_companion()
                    if comp:
                        animator = CompanionAnimator(comp)
                except Exception:
                    pass
                continue

            cmd_ctx = CommandContext(
                llm_engine=llm_engine,
                session_store=session_store,
                compact_service=compact_service,
                console=console,
                app_config=app_config,
                memory_dir=memory_dir,
                permissions=permissions,
                run_dream=lambda: _run_dream(llm_engine, memory_dir, permissions),
                cost_tracker=cost_tracker,
                new_session_store=lambda: SessionStore(
                    cwd=cwd,
                    model=app_config.model,
                    mode=current_session_mode(),
                ),
                reconfigure_mode=_apply_session_mode,
            )
            handle_command(cmd_name, cmd_args, cmd_ctx)
            session_store = cmd_ctx.session_store
            continue

        # 接近 token 限制时自动压缩上下文
        if should_compact(llm_engine.get_messages(), 
                          model=app_config.model,
                          last_input_tokens=cost_tracker.last_input_tokens):
            console.print("[dim]Auto-compacting conversation…[/dim]")
            try:
                new_msgs, _ = compact_service.compact(llm_engine.get_messages(), llm_engine.get_system_prompt())
                llm_engine.set_messages(new_msgs)
                console.print(f"[dim]Context compressed to {estimate_tokens(new_msgs):,} tokens.[/dim]")
            except Exception as e:
                console.print(f"[dim red]Auto-compact failed: {e}[/dim red]")

        # 检查用户是否在直接和伴侣对话 — 跳过 Claude，让伴侣通过观察者直接回复
        _companion_addressed = False
        try:
            from .buddy.companion import get_companion
            from .buddy.storage import load_companion_muted
            from .buddy.observer import fire_companion_observer, _is_addressed
            if not load_companion_muted():
                comp = get_companion()
                if comp and _is_addressed(user_input, comp.name):
                    _companion_addressed = True
                    import threading
                    reply_event = threading.Event()
                    def _direct_reply(text: str) -> None:
                        _set_reaction(text, print_to_terminal=True)
                        reply_event.set()
                    fire_companion_observer(
                        '', comp, llm_engine._client, _direct_reply,
                        model=app_config.buddy_model or app_config.model,
                        user_msg=user_input,
                    )
                    # 等待伴侣回复，最长 10 秒
                    reply_event.wait(timeout=10)
        except Exception:
            pass

        if _companion_addressed:
            continue
        # NOTE： MAIN 主循环在这里提交用户输入，进入 LLMEngine 的 agent 循环（run_query → engine.submit），模型会根据输入和上下文决定是否调用工具，直到完成响应。期间会持续检查 Esc 取消和 worker 通知。
        # 接收用户输入，提交查询，流式输出响应
        run_query(llm_engine, _parse_input(user_input), print_mode=False, permissions=permissions)
        # 等待worker通知并处理，确保在每轮对话结束后及时响应后台任务更新
        _get_all_worker_notifications()

        # 每轮对话结束后在后台触发伴侣观察者
        try:
            from .buddy.companion import get_companion
            from .buddy.storage import load_companion_muted
            from .buddy.observer import fire_companion_observer
            if not load_companion_muted():
                comp = get_companion()
                if comp and llm_engine._messages:
                    last_msg = llm_engine._messages[-1]
                    if last_msg.get("role") == "assistant":
                        content = last_msg.get("content", "")
                        if isinstance(content, str):
                            assistant_text = content
                        elif isinstance(content, list):
                            parts = []
                            for block in content:
                                if isinstance(block, dict) and block.get("type") == "text":
                                    parts.append(block.get("text", ""))
                                elif hasattr(block, "text"):
                                    parts.append(block.text)
                            assistant_text = ' '.join(parts)
                        else:
                            assistant_text = str(content)
                        if assistant_text.strip():
                            fire_companion_observer(
                                assistant_text, comp, llm_engine._client, _set_reaction,
                                model=app_config.buddy_model or app_config.model,
                                user_msg=user_input,
                            )
        except Exception:
            pass  # Non-essential

        # 对话后处理：提取 <memory> 标签中的记忆内容
        text = llm_engine.last_assistant_text()
        for mem in extract_memory_tags(text):
            append_to_daily_log(memory_dir, mem)

        # 自动 dream 门控检查
        current_sid = session_store.session_id if session_store else session_id
        sessions_path = session_store._dir if session_store else None
        if app_config.auto_dream and should_auto_dream(
            memory_dir,
            min_hours=app_config.dream_interval_hours,
            min_sessions=app_config.dream_min_sessions,
            current_session_id=current_sid,
            sessions_dir=sessions_path,
        ):
            if try_acquire_lock(memory_dir):
                console.print("\n[dim]Auto-dream triggered (enough time + sessions since last consolidation)…[/dim]")
                _run_dream(llm_engine, memory_dir, permissions)
                release_lock(memory_dir)
    # End of while REPL loop

    # 退出时打印费用摘要
    if cost_tracker.total_cost_usd > 0:
        console.print(f"\n[dim]{cost_tracker.format_cost()}[/dim]")


def _handle_sandbox_command(
    user_input: str, mgr: SandboxManager, con: Console
) -> None:
    """
    处理 /sandbox REPL 命令。

    对应 commands/sandbox-toggle/sandbox-toggle.tsx。

    Args:
        user_input: 用户输入的完整命令字符串
        mgr: 沙箱管理器实例
        con: Rich Console 实例

    子命令:
        /sandbox           -- 交互式设置
        /sandbox status    -- 显示当前状态
        /sandbox exclude <pattern> -- 添加排除命令
        /sandbox mode <auto-allow|regular|disabled> -- 设置模式

    Example:
        >>> _handle_sandbox_command("/sandbox status", mgr, console)
    """
    parts = user_input.strip().split(maxsplit=2)  
    # parts[0] 是 "/sandbox"，parts[1] 是子命令（如 "status"），parts[2] 是子命令参数（如排除模式或设置模式）
    subcmd = parts[1] if len(parts) > 1 else "" 

    if subcmd == "status" or subcmd == "":
        _show_sandbox_status(mgr, con)
    elif subcmd == "exclude" and len(parts) > 2:
        pattern = parts[2].strip("\"'")
        msg = mgr.add_excluded_command(pattern)
        mgr.save()
        con.print(f"[green]{msg}[/green]")
    elif subcmd == "mode" and len(parts) > 2:
        msg = mgr.set_mode(parts[2])
        mgr.save()
        con.print(f"[green]{msg}[/green]")
    else:
        _interactive_sandbox_setup(mgr, con)


def _show_sandbox_status(mgr: SandboxManager, con: Console) -> None:
    """
    显示沙箱状态信息。

    对应 SandboxConfigTab + SandboxDependenciesTab。

    Args:
        mgr: 沙箱管理器实例
        con: Rich Console 实例

    Example:
        >>> _show_sandbox_status(sandbox_mgr, console)
    """
    dep = mgr.check_dependencies()
    mode = (
        "auto-allow"
        if mgr.is_auto_allow()
        else ("regular" if mgr.config.enabled else "disabled")
    )
    con.print("[bold]Sandbox Status[/bold]")
    con.print(f"  Mode: [cyan]{mode}[/cyan]")
    con.print(f"  Enabled: {'yes' if mgr.is_enabled() else 'no'}")
    con.print(
        f"  Network isolation: {'yes' if mgr.config.unshare_net else 'no'}"
    )
    if dep.errors:
        con.print("[bold red]Dependency errors:[/bold red]")
        for e in dep.errors:
            con.print(f"  [red]{e}[/red]")
    if dep.warnings:
        for w in dep.warnings:
            con.print(f"  [yellow]{w}[/yellow]")
    if mgr.config.excluded_commands:
        con.print("[bold]Excluded commands:[/bold]")
        for cmd in mgr.config.excluded_commands:
            con.print(f"  - {cmd}")


def _interactive_sandbox_setup(mgr: SandboxManager, con: Console) -> None:
    """
    交互式沙箱模式选择。

    提供三种模式供用户选择：auto-allow、regular、disabled。
    对应 SandboxModeTab Select。

    Args:
        mgr: 沙箱管理器实例
        con: Rich Console 实例

    Example:
        >>> _interactive_sandbox_setup(sandbox_mgr, console)
    """
    dep: DependencyCheck = mgr.check_dependencies()
    if dep.errors:
        con.print("[bold red]Cannot enable sandbox:[/bold red]")
        for e in dep.errors:
            con.print(f"  [red]{e}[/red]")
        return

    con.print("[bold]Configure sandbox mode:[/bold]")
    con.print("  [1] auto-allow -- bash commands auto-approved in sandbox")
    con.print("  [2] regular    -- bash commands still need confirmation")
    con.print("  [3] disabled   -- no sandbox")
    choice = input("  Select [1/2/3]: ").strip()
    mode_map = {"1": "auto-allow", "2": "regular", "3": "disabled"}
    mode = mode_map.get(choice)
    if mode:
        msg = mgr.set_mode(mode)
        mgr.save()
        con.print(f"[green]{msg}[/green]")
    else:
        con.print("[dim]Cancelled[/dim]")


if __name__ == "__main__":
    main()
