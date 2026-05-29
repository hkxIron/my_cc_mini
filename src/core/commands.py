"""斜杠命令系统 — 解析与分发。

本模块实现了类似 claude-code 的 ``src/commands.ts`` 的斜杠命令系统，
负责将用户输入的 /command 文本解析为命令名和参数，并分发给对应的处理函数执行。
支持内置命令（help、compact、resume、history 等）和技能调用（/skill-name）。

Modelled after claude-code's ``src/commands.ts``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from rich.console import Console
from rich.table import Table

from .coordinator import current_session_mode, match_session_mode

if TYPE_CHECKING:
    from .compact import CompactService
    from .config import AppConfig
    from .cost_tracker import CostTracker
    from .llm_engine import LLMEngine
    from .permissions import PermissionChecker
    from .session import SessionStore


# ---------------------------------------------------------------------------
# Context bundle passed to every command handler
# ---------------------------------------------------------------------------

@dataclass
class CommandContext:
    """命令执行上下文，封装所有命令处理函数所需的依赖。

    该数据类将引擎、会话存储、配置等对象打包传递给每个命令处理函数，
    避免全局状态依赖。

    Args:
        engine: AI 引擎实例，管理对话消息和模型调用
        session_store: 会话持久化存储
        compact_service: 对话压缩服务
        console: Rich 控制台输出对象
        app_config: 应用配置
        memory_dir: 记忆系统目录路径
        permissions: 权限检查器
        run_dream: 记忆整理（dream）回调函数
        cost_tracker: 成本跟踪器
        new_session_store: 创建新会话存储的工厂函数
        reconfigure_mode: 重新配置模式的回调函数

    Example:
        >>> ctx = CommandContext(engine=engine, session_store=store,
        ...     compact_service=compact, console=Console(), app_config=cfg)
    """
    llm_engine: LLMEngine
    session_store: SessionStore | None
    compact_service: CompactService
    console: Console
    app_config: AppConfig
    memory_dir: Path | None = None
    permissions: PermissionChecker | None = None
    run_dream: object = None
    cost_tracker: CostTracker | None = None
    new_session_store: object = None
    reconfigure_mode: object = None


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def parse_command(text: str) -> tuple[str, str] | None:
    """解析用户输入文本，提取斜杠命令名称和参数。

    如果文本以 ``/`` 开头，则解析为命令；否则返回 None。

    Args:
        text: 用户输入的原始文本

    Returns:
        如果是命令则返回 (命令名, 参数字符串) 的元组，否则返回 None

    Example:
        >>> parse_command("/compact 保留最近10条")
        ("compact", "保留最近10条")
        >>> parse_command("hello")
        None
    """
    text = text.strip()
    if not text.startswith("/"):
        return None
    parts = text.split(None, 1) # 默认为空格分割成两部分，第一部分是命令名，第二部分是参数字符串
    name = parts[0][1:].lower()  # 去掉开头的 /，并转小写, name为命令名，args为参数
    args = parts[1] if len(parts) > 1 else ""
    return name, args


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------

def _cmd_help(ctx: CommandContext, args: str) -> None:
    """显示所有可用命令的帮助表格。

    Args:
        ctx: 命令上下文
        args: 命令参数（本命令忽略参数）

    Returns:
        None（直接输出到控制台）

    Example:
        >>> _cmd_help(ctx, "")
        # 打印命令列表表格
    """
    table = Table(title="Available Commands", show_header=True, header_style="bold cyan")
    table.add_column("Command", style="green")
    table.add_column("Description")
    for name, desc, _ in _COMMAND_TABLE:
        table.add_row(f"/{name}", desc)
    ctx.console.print(table)


def _cmd_compact(ctx: CommandContext, args: str) -> None:
    """压缩对话上下文，减少 token 使用量。

    将当前对话消息列表通过 CompactService 进行摘要压缩，
    减少上下文长度以节省 token 消耗。

    Args:
        ctx: 命令上下文
        args: 可选的压缩指令（传递给压缩服务作为自定义指令）

    Returns:
        None（直接输出压缩结果到控制台）

    Example:
        >>> _cmd_compact(ctx, "保留关键代码讨论")
    """
    from .compact import estimate_tokens

    messages = ctx.llm_engine.get_messages()
    if len(messages) < 4:
        ctx.console.print("[dim]Too few messages to compact.[/dim]")
        return

    pre_tokens = estimate_tokens(messages)
    ctx.console.print(f"[dim]Compacting {len(messages)} messages (~{pre_tokens:,} tokens)…[/dim]")

    new_msgs, summary = ctx.compact_service.compact(
        messages, ctx.llm_engine.get_system_prompt(), custom_instructions=args,
    )
    # 更新message列表
    ctx.llm_engine.set_messages(new_msgs)

    # 如果有会话存储，将压缩后的状态持久化
    if ctx.session_store is not None:
        _persist_compacted(ctx, new_msgs)

    post_tokens = estimate_tokens(new_msgs)
    ctx.console.print(
        f"[green]✓[/green] Compacted: {pre_tokens:,} → {post_tokens:,} tokens "
        f"({len(messages)} → {len(new_msgs)} messages)"
    )


def _persist_compacted(ctx: CommandContext, new_msgs: list[dict]) -> None:
    """将压缩后的消息重新写入当前会话存储。

    用压缩后的消息列表覆盖原有的 JSONL 文件，确保会话文件
    与内存中的消息保持一致。

    Args:
        ctx: 命令上下文
        new_msgs: 压缩后的消息列表

    Returns:
        None

    Example:
        >>> _persist_compacted(ctx, compacted_messages)
    """
    if ctx.session_store is None:
        return
    # Create a new session store pointing to the same session id,
    # overwrite the JSONL with the compacted messages.
    import json
    from .session import _serialize_message, _now_iso
    path = ctx.session_store._jsonl_path
    # 覆盖写入压缩后的消息到 JSONL 文件
    with open(path, "w", encoding="utf-8") as fh:
        for msg in new_msgs:
            safe = _serialize_message(msg)
            safe["_ts"] = _now_iso()
            fh.write(json.dumps(safe, ensure_ascii=False) + "\n")
    ctx.session_store._message_count = len(new_msgs)
    ctx.session_store._save_meta()


def _cmd_history(ctx: CommandContext, args: str) -> None:
    """列出当前目录下的所有保存会话历史。

    显示会话 ID、标题、消息数量和最后更新时间。

    Args:
        ctx: 命令上下文
        args: 命令参数（本命令忽略参数）

    Returns:
        None（直接输出到控制台）

    Example:
        >>> _cmd_history(ctx, "")
        # 打印会话历史表格
    """
    from .session import SessionStore

    cwd = str(os.getcwd())
    sessions = SessionStore.list_sessions(cwd)
    if not sessions:
        ctx.console.print("[dim]No saved sessions for this directory.[/dim]")
        return

    table = Table(title="Session History", show_header=True, header_style="bold cyan")
    table.add_column("#", style="dim", width=4)
    table.add_column("ID", style="dim", width=10)
    table.add_column("Title")
    table.add_column("Messages", justify="right", width=8)
    table.add_column("Updated", width=20)

    for i, meta in enumerate(sessions, 1):
        table.add_row(
            str(i),
            meta.session_id[:8],
            meta.title[:50],
            str(meta.message_count),
            meta.updated_at[:19].replace("T", " "),
        )
    ctx.console.print(table)


def _cmd_resume(ctx: CommandContext, args: str) -> None:
    """恢复一个历史会话，加载其消息到当前引擎。

    支持通过序号或会话 ID 前缀来选择要恢复的会话。
    恢复时会自动匹配会话的模式（协调者/普通模式）。

    Args:
        ctx: 命令上下文
        args: 会话序号或会话 ID 前缀（空则显示列表和用法提示）

    Returns:
        None（直接输出到控制台）

    Example:
        >>> _cmd_resume(ctx, "1")      # 恢复第一个会话
        >>> _cmd_resume(ctx, "abc123") # 按 ID 前缀恢复
    """
    from .session import SessionStore

    cwd = str(os.getcwd())
    sessions = SessionStore.list_sessions(cwd)

    if not sessions:
        ctx.console.print("[dim]No saved sessions to resume.[/dim]")
        return

    if not args:
        # 没有参数时，显示历史列表并提示用法
        _cmd_history(ctx, "")
        ctx.console.print("\n[dim]Usage: /resume <number> or /resume <session-id>[/dim]")
        return

    # 尝试将参数解析为数字索引
    target_meta = None
    try:
        idx = int(args.strip()) - 1
        if 0 <= idx < len(sessions):
            target_meta = sessions[idx]
    except ValueError:
        pass

    # 尝试将参数作为 session-id 前缀匹配
    if target_meta is None:
        needle = args.strip().lower()
        for meta in sessions:
            if meta.session_id.lower().startswith(needle):
                target_meta = meta
                break

    if target_meta is None:
        ctx.console.print(f"[red]Session not found: {args}[/red]")
        return

    # 如果恢复的是当前会话，跳过
    if ctx.session_store and target_meta.session_id == ctx.session_store.session_id:
        ctx.console.print("[dim]Already in this session.[/dim]")
        return

    # 加载目标会话的消息
    meta, messages = SessionStore.load_session(target_meta.session_id, cwd)
    if not messages:
        ctx.console.print("[red]Session has no messages.[/red]")
        return

    # 匹配会话模式（协调者 vs 普通模式）
    warning = None
    session_mode = meta.mode if meta is not None else None
    if callable(ctx.reconfigure_mode):
        warning = ctx.reconfigure_mode(session_mode)
    else:
        warning = match_session_mode(session_mode)

    # 创建新的会话存储实例指向恢复的会话
    new_store = ctx.new_session_store  # type: ignore[call-arg]
    resumed_store = type(ctx.session_store)(  # type: ignore[arg-type]
        cwd=cwd,
        model=ctx.app_config.model,
        session_id=target_meta.session_id,
        mode=current_session_mode(),
    ) if ctx.session_store else None

    ctx.llm_engine.set_messages(messages)
    if resumed_store is not None:
        ctx.llm_engine.set_session_store(resumed_store)
        ctx.session_store = resumed_store  # type: ignore[assignment]

    ctx.console.print(
        f"[green]✓[/green] Resumed session [bold]{target_meta.session_id[:8]}[/bold]: "
        f"{target_meta.title[:50]}  ({len(messages)} messages)"
    )
    if warning:
        ctx.console.print(f"[yellow]{warning}[/yellow]")


def _cmd_clear(ctx: CommandContext, args: str) -> None:
    """清空当前对话并开启新会话。

    清除引擎中的所有消息，创建新的会话存储实例。

    Args:
        ctx: 命令上下文
        args: 命令参数（本命令忽略参数）

    Returns:
        None

    Example:
        >>> _cmd_clear(ctx, "")
    """
    ctx.llm_engine.set_messages([])
    if callable(ctx.new_session_store):
        new_store = ctx.new_session_store()
        ctx.llm_engine.set_session_store(new_store)
        ctx.session_store = new_store  # type: ignore[assignment]
    ctx.console.print("[green]✓[/green] Conversation cleared. New session started.")


def _cmd_memory(ctx: CommandContext, args: str) -> None:
    """显示当前记忆索引（MEMORY.md 的内容）。

    Args:
        ctx: 命令上下文
        args: 命令参数（本命令忽略参数）

    Returns:
        None

    Example:
        >>> _cmd_memory(ctx, "")
    """
    from .memory import load_memory_index

    if ctx.memory_dir is None:
        ctx.console.print("[dim]Memory system not configured.[/dim]")
        return
    index = load_memory_index(ctx.memory_dir)
    if index:
        ctx.console.print(index)
    else:
        ctx.console.print("[dim]No memories yet. Use /dream to consolidate daily logs.[/dim]")


def _cmd_remember(ctx: CommandContext, args: str) -> None:
    """将一条笔记保存到每日日志中。

    Args:
        ctx: 命令上下文
        args: 要记住的文本内容

    Returns:
        None

    Example:
        >>> _cmd_remember(ctx, "用户偏好使用 pytest 而非 unittest")
    """
    from .memory import append_to_daily_log

    if ctx.memory_dir is None:
        ctx.console.print("[dim]Memory system not configured.[/dim]")
        return
    if not args.strip():
        ctx.console.print("[dim]Usage: /remember <text>[/dim]")
        return
    append_to_daily_log(ctx.memory_dir, args.strip())
    ctx.console.print("[dim]Saved to daily log.[/dim]")


def _cmd_dream(ctx: CommandContext, args: str) -> None:
    """执行记忆整理（dream consolidation），将每日日志整合为主题文件。

    Args:
        ctx: 命令上下文
        args: 命令参数（本命令忽略参数）

    Returns:
        None

    Example:
        >>> _cmd_dream(ctx, "")
    """
    if ctx.run_dream is None or not callable(ctx.run_dream):
        ctx.console.print("[dim]Dream not available.[/dim]")
        return
    # ctx.run_dream() 实际调用的是 main.py:1106 注入的 lambda：
    # run_dream=lambda: _run_dream(engine, memory_dir, permissions)
    ctx.run_dream()


def _cmd_skills(ctx: CommandContext, args: str) -> None:
    """列出所有可用的技能（skills）。

    Args:
        ctx: 命令上下文
        args: 命令参数（本命令忽略参数）

    Returns:
        None（直接输出技能列表表格到控制台）

    Example:
        >>> _cmd_skills(ctx, "")
    """
    from .skills import list_skills

    skills = list_skills(user_invocable_only=True)
    if not skills:
        ctx.console.print("[dim]No skills available.[/dim]")
        return

    table = Table(title="Available Skills", show_header=True, header_style="bold cyan")
    table.add_column("Command", style="green")
    table.add_column("Source", style="dim", width=8)
    table.add_column("Description")
    for s in skills:
        hint = f" [{s.argument_hint}]" if s.argument_hint else ""
        table.add_row(f"/{s.name}{hint}", s.source, s.description)
    ctx.console.print(table)


def _cmd_cost(ctx: CommandContext, args: str) -> None:
    """显示当前会话的 token 使用量和费用摘要。

    Args:
        ctx: 命令上下文
        args: 命令参数（本命令忽略参数）

    Returns:
        None

    Example:
        >>> _cmd_cost(ctx, "")
    """
    if ctx.cost_tracker is None:
        ctx.console.print("[dim]Cost tracking is not available.[/dim]")
        return
    ctx.console.print(ctx.cost_tracker.format_cost())


def _cmd_model(ctx: CommandContext, args: str) -> None:
    """显示或切换当前使用的 AI 模型。

    如果提供了参数，直接切换到指定模型；
    如果没有参数且使用 Anthropic 提供商，显示交互式模型选择界面。

    Args:
        ctx: 命令上下文
        args: 要切换的模型名称（空则显示交互式选择器）

    Returns:
        None

    Example:
        >>> _cmd_model(ctx, "opus")       # 直接切换到 opus
        >>> _cmd_model(ctx, "")           # 显示交互式选择界面
    """
    from .config import resolve_model, default_max_tokens_for_model, DEFAULT_MODEL

    provider = ctx.app_config.provider

    if args:
        ctx.llm_engine.set_model(args.strip())
        actual = ctx.llm_engine.get_model()
        ctx.console.print(
            f"[green]✓[/green] Set model to [bold]{actual}[/bold]  "
            f"(max_tokens={default_max_tokens_for_model(actual, provider=provider)})")
        return

    # 非 Anthropic 提供商只显示当前模型信息
    if provider != "anthropic":
        current = ctx.llm_engine.get_model()
        ctx.console.print(
            f"[dim]Current model: {current}[/dim]\n"
            f"[dim]Use /model <name> to switch models for the {provider} provider.[/dim]"
        )
        return

    from prompt_toolkit import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import Layout
    from prompt_toolkit.layout.containers import Window
    from prompt_toolkit.layout.controls import FormattedTextControl

    current = ctx.llm_engine.get_model()

    # 模型营销名称映射表
    _NAMES = {
        "claude-sonnet-4-6": "Sonnet 4.6", "claude-sonnet-4-5": "Sonnet 4.5",
        "claude-sonnet-4": "Sonnet 4", "claude-opus-4-6": "Opus 4.6",
        "claude-opus-4-5": "Opus 4.5", "claude-opus-4-1": "Opus 4.1",
        "claude-opus-4": "Opus 4", "claude-haiku-4-5": "Haiku 4.5",
        "claude-3-5-haiku": "Haiku 3.5",
    }
    display = next((n for p, n in _NAMES.items() if p in current), "Sonnet 4.6")

    # (别名, 标签, 描述) — 来自 modelOptions.ts PAYG 1P 路径
    # 1M context variants omitted: require SDK betas not available in cc-mini
    options = [
        (DEFAULT_MODEL, "Default (recommended)", f"Use the default model (currently {display}) · $3/$15 per Mtok"),
        ("sonnet",      "Sonnet",                "Sonnet 4.6 · Best for everyday tasks · $3/$15 per Mtok"),
        ("opus",        "Opus",                  "Opus 4.6 · Most capable for complex work · $5/$25 per Mtok"),
        ("haiku",       "Haiku",                 "Haiku 4.5 · Fastest for quick answers · $1/$5 per Mtok"),
    ]

    effort_levels = ["low", "medium", "high"]
    effort_sym = {"low": "◑", "medium": "◕", "high": "●"}

    # 初始化光标位置为当前模型对应的选项
    cursor = [0]
    for i, (alias, _, _) in enumerate(options):
        if resolve_model(alias) == current:
            cursor[0] = i
            break

    effort_idx = [2]
    result: list[str | None] = [None]
    max_label = max(len(l) for _, l, _ in options)

    # 设置键盘绑定
    kb = KeyBindings()

    @kb.add("up")
    def _(e): cursor.__setitem__(0, (cursor[0] - 1) % len(options))
    @kb.add("down")
    def _(e): cursor.__setitem__(0, (cursor[0] + 1) % len(options))
    @kb.add("left")
    def _(e): effort_idx.__setitem__(0, (effort_idx[0] - 1) % len(effort_levels))
    @kb.add("right")
    def _(e): effort_idx.__setitem__(0, (effort_idx[0] + 1) % len(effort_levels))

    @kb.add("enter")
    def _(e):
        result[0] = options[cursor[0]][0]
        e.app.exit()

    # 数字键快速选择
    for i in range(min(len(options), 9)):
        @kb.add(str(i + 1))
        def _(e, idx=i):
            cursor[0] = idx
            result[0] = options[idx][0]
            e.app.exit()

    @kb.add("escape")
    @kb.add("c-c")
    def _(e): e.app.exit()

    def _tokens():
        """生成交互式选择界面的格式化文本 token 列表。"""
        t = [("bold ansibrightcyan", "  Select model\n"),
             ("ansigray", "  Switch between Claude models. Applies to this session and future\n"
                          "  Claude Code sessions. For other/previous model names, specify with --model.\n\n")]
        for i, (alias, label, desc) in enumerate(options):
            is_cur = i == cursor[0]
            is_active = resolve_model(alias) == current
            ptr = "❯" if is_cur else " "
            sty = "ansibrightcyan" if is_cur else ""
            chk = " ✔" if is_active else ""
            t.append((sty, f"  {ptr} {i+1}. {(label + chk).ljust(max_label + 3)}"))
            t.append(("ansigray", desc))
            t.append(("", "\n"))

        eff = effort_levels[effort_idx[0]]
        t.append(("", "\n"))
        t.append(("ansigray", "  Effort: "))
        for lvl in effort_levels:
            s = "bold ansibrightcyan" if lvl == eff else "ansigray"
            t.append((s, f" {effort_sym[lvl]} {lvl} "))
        t.append(("", "\n"))
        t.append(("ansigray", "  ↑↓ select · ←→ effort · ↵ confirm · esc cancel"))
        return t

    app: Application = Application(
        layout=Layout(Window(FormattedTextControl(_tokens))),
        key_bindings=kb, full_screen=False)

    try:
        app.run()
    except (EOFError, KeyboardInterrupt):
        pass

    if result[0] is None:
        ctx.console.print(f"[dim]Kept model as {current}[/dim]")
        return

    ctx.llm_engine.set_model(result[0])
    actual = ctx.llm_engine.get_model()
    eff = effort_levels[effort_idx[0]]
    ctx.console.print(
        f"[green]✓[/green] Set model to [bold]{actual}[/bold]  "
        f"(max_tokens={default_max_tokens_for_model(actual, provider=provider)}, effort={eff})"
    )


# ---------------------------------------------------------------------------
# Command registry
# ---------------------------------------------------------------------------

# (name, description, handler) — 命令注册表
_COMMAND_TABLE: list[tuple[str, str, object]] = [
    ("help",     "Show available commands",                         _cmd_help),
    ("compact",  "Compress conversation context [instructions]",    _cmd_compact),
    ("resume",   "Resume a past session [number|session-id]",       _cmd_resume),
    ("history",  "List saved sessions for this directory",          _cmd_history),
    ("clear",    "Clear conversation, start new session",           _cmd_clear),
    ("memory",   "Show current memory index",                       _cmd_memory),
    ("remember", "Save a note to the daily log [text]",             _cmd_remember),
    ("dream",    "Consolidate daily logs into topic files",          _cmd_dream),
    ("skills",   "List all available skills",                       _cmd_skills),
    ("cost",    "Show token usage and cost summary",               _cmd_cost),
    ("model",   "Show or switch model [model-name]",               _cmd_model),
]

# 命令名到处理函数的映射字典
_HANDLERS: dict[str, object] = {name: handler for name, _, handler in _COMMAND_TABLE}


def handle_command(name: str, args: str, ctx: CommandContext) -> bool:
    """分发斜杠命令。返回 True 表示命令已处理，False 表示未识别。
    如：/memory, /model, /session, /compact, /help 等

    如果命令名不匹配内置命令，则尝试从技能注册表中查找并执行。

    Args:
        name: 命令名称（不含前导 /）
        args: 命令参数字符串
        ctx: 命令执行上下文

    Returns:
        True 如果命令被成功处理，False 如果命令未知

    Example:
        >>> handle_command("help", "", ctx)
        True
        >>> handle_command("unknown_cmd", "", ctx)
        False
    """
    handler = _HANDLERS.get(name)
    if handler is not None:
        handler(ctx, args)  # type: ignore[operator]
        return True

    # 尝试作为技能调用
    from .skills import get_skill
    skill = get_skill(name)
    if skill is not None:
        return _execute_skill(skill, args, ctx)

    ctx.console.print(f"[red]Unknown command: /{name}[/red]  (try /help or /skills)")
    return False


def _execute_skill(skill, args: str, ctx: CommandContext) -> bool:
    """执行一个技能 — 内联模式或隔离模式。

    内联模式（默认）：将技能提示词注入当前对话，让引擎处理。
    隔离模式（fork）：在独立的上下文中运行技能（保存消息、清空、执行、恢复原始消息）。
    匹配 claude-code 的 ``context: 'fork'`` 行为。

    Args:
        skill: 技能对象
        args: 传递给技能的参数字符串
        ctx: 命令执行上下文

    Returns:
        True 表示技能已执行

    Example:
        >>> _execute_skill(simplify_skill, "focus on performance", ctx)
        True
    """
    from .main import run_query

    prompt = skill.get_prompt(args)
    if not prompt:
        ctx.console.print(f"[dim]Skill /{skill.name} produced no prompt.[/dim]")
        return True

    ctx.console.print(f"[dim]Running skill: /{skill.name}…[/dim]")

    if skill.context == "fork":
        # 隔离执行：保存当前消息，清空后执行，最后恢复
        saved = list(ctx.llm_engine.get_messages())
        ctx.llm_engine.set_messages([])
        try:
            permissions = ctx.permissions
            run_query(ctx.llm_engine, prompt, print_mode=False, permissions=permissions)
        finally:
            # 恢复原始消息（隔离执行的结果不保留）
            ctx.llm_engine.set_messages(saved)
    else:
        # 内联执行：将提示词注入正在进行的对话
        permissions = ctx.permissions
        run_query(ctx.llm_engine, prompt, print_mode=False, permissions=permissions)

    return True
