"""
系统提示词（System Prompt）构建模块。

本模块负责组装发送给 LLM 的系统提示词，包含基础角色定义、环境信息、
Git 状态、CLAUDE.md 项目配置文件内容、记忆系统上下文以及伴侣系统介绍等。
系统提示词为模型提供了工作上下文，使其能正确理解当前项目环境并给出相关回答。
"""

import subprocess
from datetime import date
from pathlib import Path

_BASE_PROMPT = """\
You are Claude Code, an AI assistant for software engineering tasks in the terminal.
You help with coding tasks by reading files, editing code, running commands, and searching codebases.

Guidelines:
- Always read a file before editing it
- Prefer small, targeted edits over rewriting large sections
- Run tests after making changes when test commands are available
- Use Glob/Grep to find relevant files before reading them all

Use the AskUserQuestion tool when you need to ask the user questions during execution. This allows you to:
1. Gather user preferences or requirements
2. Clarify ambiguous instructions
3. Get decisions on implementation choices as you work
4. Offer choices to the user about what direction to take

Usage notes:
- Users will always be able to select "Other" to provide custom text input
- Use multiSelect: true to allow multiple answers to be selected for a question
- If you recommend a specific option, make that the first option in the list and add "(Recommended)" at the end of the label"""


def build_system_prompt(cwd: str | None = None, memory_dir: Path | None = None) -> str:
    """
    构建完整的系统提示词。

    将基础提示、环境信息、Git 状态、CLAUDE.md 内容、记忆系统上下文
    以及伴侣介绍等多个部分组装为一个完整的系统提示词字符串。

    Args:
        cwd: 当前工作目录路径，默认为 Path.cwd()
        memory_dir: 记忆存储目录路径，传入 None 则跳过记忆部分

    Returns:
        组装完成的系统提示词字符串

    Example:
        >>> prompt = build_system_prompt(cwd="/home/user/project")
        >>> "Claude Code" in prompt
        True
        >>> "Working directory: /home/user/project" in prompt
        True
    """
    parts: list[str] = [_BASE_PROMPT]
    parts.append(f"\n# Environment\nToday's date: {date.today().isoformat()}")

    cwd = cwd or str(Path.cwd())
    parts.append(f"Working directory: {cwd}")

    # 获取 Git 仓库状态信息
    git_status = _get_git_status(cwd)
    if git_status:
        parts.append(f"\n# Git Status\n{git_status}")

    # 读取项目根目录的 CLAUDE.md 配置文件
    claude_md = _find_claude_md(cwd)
    if claude_md:
        parts.append(f"\n# CLAUDE.md\n{claude_md}")

    # 记忆系统上下文（如果启用）
    if memory_dir is not None:
        from .memory import build_memory_system_section
        parts.append(build_memory_system_section(memory_dir))

    # 伴侣系统介绍文本（如果已孵化且未静音）
    companion_text = _get_companion_intro()
    if companion_text:
        parts.append(f"\n{companion_text}")

    return "\n".join(parts)


def _get_git_status(cwd: str) -> str:
    """
    获取当前工作目录的 Git 状态信息。

    通过调用 git 命令获取当前分支名、文件变更状态和最近提交记录。

    Args:
        cwd: 要查询 Git 状态的目录路径

    Returns:
        格式化的 Git 状态字符串；如果不在 Git 仓库中或出错则返回空字符串

    Example:
        >>> status = _get_git_status("/home/user/my-repo")
        >>> "Branch: main" in status
        True
    """
    try:
        # 获取当前分支名
        branch = subprocess.run(
            ["git", "branch", "--show-current"],
            capture_output=True, text=True, cwd=cwd, timeout=5,
        ).stdout.strip()

        # 获取文件变更状态（截断到 2000 字符防止过长）
        status = subprocess.run(
            ["git", "status", "--short"],
            capture_output=True, text=True, cwd=cwd, timeout=5,
        ).stdout.strip()[:2000]

        # 获取最近 5 条提交日志
        log = subprocess.run(
            ["git", "log", "--oneline", "-5"],
            capture_output=True, text=True, cwd=cwd, timeout=5,
        ).stdout.strip()

        if not branch and not status and not log:
            return ""

        parts = []
        if branch:
            parts.append(f"Branch: {branch}")
        if status:
            parts.append(f"Status:\n{status}")
        if log:
            parts.append(f"Recent commits:\n{log}")
        return "\n".join(parts)
    except Exception:
        return ""


def _get_companion_intro() -> str:
    """
    获取伴侣系统介绍文本。

    如果用户已孵化伴侣且未将其静音，返回包含伴侣名称和物种的介绍文本，
    用于嵌入系统提示词中让模型了解伴侣的存在。

    Returns:
        伴侣介绍文本字符串；如果未启用或出错则返回空字符串

    Example:
        >>> intro = _get_companion_intro()
        >>> # 如果伴侣已孵化: "You have a companion named Pixel (fox)..."
    """
    try:
        from .buddy.companion import get_companion
        from .buddy.storage import load_companion_muted
        from .buddy.prompt import companion_intro_text

        # 如果伴侣被静音则不显示介绍
        if load_companion_muted():
            return ""
        companion = get_companion()
        if companion is None:
            return ""
        return companion_intro_text(companion.name, companion.species)
    except Exception:
        return ""


def _find_claude_md(cwd: str) -> str:
    """
    查找并读取工作目录下的 CLAUDE.md 文件。

    CLAUDE.md 是项目级配置文件，包含项目特定的指令和上下文信息。
    内容会被截断到 10000 字符以避免过长。

    Args:
        cwd: 要搜索 CLAUDE.md 的目录路径

    Returns:
        CLAUDE.md 文件内容字符串；如果文件不存在或读取失败则返回空字符串

    Example:
        >>> content = _find_claude_md("/home/user/project")
        >>> # 如果 /home/user/project/CLAUDE.md 存在，返回其内容
    """
    path = Path(cwd) / "CLAUDE.md"
    if path.exists():
        try:
            # 限制读取 10000 字符，防止过大的配置文件消耗过多 token
            return path.read_text(encoding="utf-8", errors="replace")[:10_000]
        except OSError:
            pass
    return ""
