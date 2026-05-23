"""KAIROS 记忆系统 — 追加式每日日志、记忆整理（dream consolidation）、会话持久化。

本模块实现了一套基于文件的长期记忆系统，灵感来自人类睡眠中的记忆巩固过程。
主要包含：
- 每日日志的追加写入
- 记忆索引（MEMORY.md）的加载
- 并发锁控制的记忆整理（dream）机制
- 自动整理触发条件判断
- <memory> 标签提取
- 系统提示词中的记忆指令构建
- JSONL 格式的会话持久化

KAIROS memory system — append-only daily logs, dream consolidation, session persistence.
"""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

MEMORY_DIR = Path.home() / ".mini-claude" / "memory"
SESSIONS_DIR = Path.home() / ".mini-claude" / "sessions"
MAX_MEMORY_INDEX_CHARS = 10_000  # MEMORY.md 的最大读取字符数
LOCK_FILE_NAME = ".consolidate-lock"
HOLDER_STALE_S = 3600  # 1 小时 — 超过此时间可以强制接管锁


# ---------------------------------------------------------------------------
# Directory helpers
# ---------------------------------------------------------------------------

def ensure_memory_dir(memory_dir: Path) -> None:
    """确保记忆目录和日志子目录存在，不存在则创建。

    Args:
        memory_dir: 记忆系统根目录路径

    Returns:
        None

    Example:
        >>> ensure_memory_dir(Path.home() / ".mini-claude" / "memory")
    """
    memory_dir.mkdir(parents=True, exist_ok=True)
    (memory_dir / "logs").mkdir(parents=True, exist_ok=True)


def daily_log_path(memory_dir: Path, today: date | None = None) -> Path:
    """获取今日日志文件路径，格式为 memory_dir/logs/YYYY/MM/YYYY-MM-DD.md。

    自动创建父目录。

    Args:
        memory_dir: 记忆系统根目录
        today: 指定日期（默认为今天）

    Returns:
        日志文件的 Path 对象

    Example:
        >>> daily_log_path(Path("/tmp/memory"))
        PosixPath('/tmp/memory/logs/2026/05/2026-05-23.md')
    """
    today = today or date.today()
    path = memory_dir / "logs" / str(today.year) / f"{today.month:02d}" / f"{today.isoformat()}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def append_to_daily_log(memory_dir: Path, entry: str) -> None:
    """向今日日志追加一条带时间戳的记录。

    Args:
        memory_dir: 记忆系统根目录
        entry: 要记录的文本内容

    Returns:
        None

    Example:
        >>> append_to_daily_log(Path("/tmp/memory"), "用户偏好 pytest")
        # 写入: - [14:30] 用户偏好 pytest
    """
    path = daily_log_path(memory_dir)
    timestamp = datetime.now().strftime("%H:%M")
    with path.open("a", encoding="utf-8") as f:
        f.write(f"- [{timestamp}] {entry}\n")


# ---------------------------------------------------------------------------
# Memory index
# ---------------------------------------------------------------------------

def load_memory_index(memory_dir: Path) -> str:
    """读取 MEMORY.md 索引文件内容，截断到最大字符数限制。

    Args:
        memory_dir: 记忆系统根目录

    Returns:
        MEMORY.md 的文本内容，文件不存在或读取失败时返回空字符串

    Example:
        >>> load_memory_index(Path("/tmp/memory"))
        "# Memory Index\\n- user_preferences.md: 用户偏好设置..."
    """
    path = memory_dir / "MEMORY.md"
    if not path.exists():
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        return text[:MAX_MEMORY_INDEX_CHARS]
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# Consolidation lock  (mirrors autoDream/consolidationLock.ts)
# Lock file mtime = lastConsolidatedAt.  Body = holder PID.
# ---------------------------------------------------------------------------

def _lock_path(memory_dir: Path) -> Path:
    """获取整理锁文件的路径。

    Args:
        memory_dir: 记忆系统根目录

    Returns:
        锁文件路径

    Example:
        >>> _lock_path(Path("/tmp/memory"))
        PosixPath('/tmp/memory/.consolidate-lock')
    """
    return memory_dir / LOCK_FILE_NAME


def read_last_consolidated_at(memory_dir: Path) -> float:
    """读取上次记忆整理完成的时间戳。

    通过锁文件的 mtime 来记录上次整理时间。

    Args:
        memory_dir: 记忆系统根目录

    Returns:
        上次整理的 epoch 时间戳（秒），从未整理过返回 0

    Example:
        >>> read_last_consolidated_at(Path("/tmp/memory"))
        1716451200.0
    """
    lp = _lock_path(memory_dir)
    try:
        return lp.stat().st_mtime
    except OSError:
        return 0.0


def try_acquire_lock(memory_dir: Path) -> bool:
    """尝试获取记忆整理锁。

    检查现有锁文件：如果持有者进程仍存活且锁未过期，则获取失败；
    否则写入当前进程 PID 接管锁。

    Args:
        memory_dir: 记忆系统根目录

    Returns:
        获取锁成功返回 True，失败返回 False

    Example:
        >>> try_acquire_lock(Path("/tmp/memory"))
        True
    """
    lp = _lock_path(memory_dir)
    my_pid = os.getpid()

    # 检查现有锁持有者
    try:
        stat = lp.stat()
        age = datetime.now().timestamp() - stat.st_mtime
        holder_pid = int(lp.read_text().strip()) # 查看lock文件中的 pid
        # If holder is alive and lock is fresh, back off
        if age < HOLDER_STALE_S:
            try:
                os.kill(holder_pid, 0)  # probe only, os.kill(pid, 0) 不发送实际信号，只是检查进程是否存在
                return False # # 进程存活，获取锁失败
            except OSError:
                pass  # holder dead, reclaim,  锁文件不存在、损坏或过期，继续执行,  进程已死，可以接管锁
    except (OSError, ValueError):
        pass  # no lock or corrupt — take it

    # 写入当前进程的 PID 作为锁持有者标识
    lp.write_text(str(my_pid))
    return True


def release_lock(memory_dir: Path) -> None:
    """释放整理锁（更新锁文件 mtime 为当前时间以标记整理完成时间）。

    注意：不删除锁文件，而是通过更新 mtime 来记录整理完成时间。

    Args:
        memory_dir: 记忆系统根目录

    Returns:
        None

    Example:
        >>> release_lock(Path("/tmp/memory"))
    """
    lp = _lock_path(memory_dir)
    try:
        now = datetime.now().timestamp()
        os.utime(lp, (now, now))
    except OSError:
        pass


def record_consolidation(memory_dir: Path) -> None:
    """记录一次整理刚刚完成（也用于手动 /dream 命令）。

    写入当前 PID 并更新锁文件时间戳。

    Args:
        memory_dir: 记忆系统根目录

    Returns:
        None

    Example:
        >>> record_consolidation(Path("/tmp/memory"))
    """
    lp = _lock_path(memory_dir)
    lp.write_text(str(os.getpid()))
    now = datetime.now().timestamp()
    os.utime(lp, (now, now))


def count_sessions_since(since_ts: float) -> int:
    """统计指定时间戳之后修改的会话文件数量。

    Args:
        since_ts: 起始时间戳（epoch 秒）

    Returns:
        符合条件的会话文件数量

    Example:
        >>> count_sessions_since(1716451200.0)
        3
    """
    if not SESSIONS_DIR.exists():
        return 0
    count = 0
    for f in SESSIONS_DIR.iterdir():
        if f.suffix == ".jsonl" and f.stat().st_mtime > since_ts:
            count += 1
    return count


def should_auto_dream(memory_dir: Path, min_hours: float, min_sessions: int,
                      current_session_id: str,
                      sessions_dir: Path | None = None) -> bool:
    """检查是否应该触发自动记忆整理。

    需要同时满足两个条件：
    1. 距离上次整理已超过 min_hours 小时
    2. 上次整理后有至少 min_sessions 个新会话

    Args:
        memory_dir: 记忆系统根目录
        min_hours: 最少间隔时间（小时）
        min_sessions: 最少新会话数
        current_session_id: 当前会话 ID（排除在计数外）
        sessions_dir: 会话目录（默认使用全局 SESSIONS_DIR）

    Returns:
        满足自动整理条件返回 True

    Example:
        >>> should_auto_dream(Path("/tmp/memory"), min_hours=8, min_sessions=3,
        ...     current_session_id="abc123")
        True
    """
    last = read_last_consolidated_at(memory_dir)
    now = datetime.now().timestamp()
    hours_since = (now - last) / 3600 if last > 0 else float("inf")

    # 门控1：时间间隔不足则不触发
    if hours_since < min_hours:
        return False

    # 门控2：统计上次整理后的新会话数（排除当前会话）
    scan_dir = sessions_dir or SESSIONS_DIR
    count = 0
    if scan_dir.exists():
        for f in scan_dir.iterdir():
            if f.suffix == ".jsonl" and current_session_id not in f.name and f.stat().st_mtime > last:
                count += 1

    return count >= min_sessions


# ---------------------------------------------------------------------------
# <memory> tag extraction
# ---------------------------------------------------------------------------

def extract_memory_tags(text: str) -> list[str]:
    """从文本中提取所有 <memory>...</memory> 标签的内容。

    Args:
        text: 包含 memory 标签的文本

    Returns:
        提取出的记忆内容列表

    Example:
        >>> extract_memory_tags("前文 <memory>用户喜欢简洁</memory> 后文")
        ["用户喜欢简洁"]
    """
    return [m.strip() for m in re.findall(r"<memory>(.*?)</memory>", text, re.DOTALL)]


# ---------------------------------------------------------------------------
# System prompt section
# ---------------------------------------------------------------------------

def build_memory_system_section(memory_dir: Path) -> str:
    """构建系统提示词中的记忆指令部分。

    生成完整的记忆系统使用说明，包括记忆类型分类、保存方式、
    访问时机等。附带当前 MEMORY.md 索引内容。

    对应 Claude Code 的 memdir.ts buildMemoryLines() — 4 类分类法、
    frontmatter 格式、保存门控和漂移警告。

    Args:
        memory_dir: 记忆系统根目录

    Returns:
        用于系统提示词的记忆指令字符串

    Example:
        >>> section = build_memory_system_section(Path("/tmp/memory"))
        >>> "Auto Memory" in section
        True
    """
    index = load_memory_index(memory_dir)

    section = f"""\

# Auto Memory

You have a persistent, file-based memory system at `{memory_dir}/`.
This directory already exists — write to it directly with the Write tool \
(do not run mkdir or check for its existence).

You should build up this memory system over time so that future conversations \
can have a complete picture of who the user is, how they'd like to collaborate \
with you, what behaviors to avoid or repeat, and the context behind the work \
the user gives you.

If the user explicitly asks you to remember something, save it immediately as \
whichever type fits best. If they ask you to forget something, find and remove \
the relevant entry.

## Types of memory

There are four discrete types of memory:

### user
Information about the user's role, goals, responsibilities, and knowledge. \
Great user memories help you tailor future behavior to the user's preferences. \
**When to save:** When you learn details about the user's role, preferences, \
responsibilities, or knowledge.

### feedback
Guidance or correction the user has given you. These are very important — they \
allow you to remain coherent and responsive across sessions. Without these, you \
will repeat the same mistakes. \
**When to save:** Any time the user corrects your approach in a way applicable \
to future conversations (e.g. "don't mock the database", "stop summarizing"). \
**Body structure:** Lead with the rule, then a **Why:** line and a \
**How to apply:** line.

### project
Information about ongoing work, goals, initiatives, bugs, or incidents not \
derivable from code or git history. \
**When to save:** When you learn who is doing what, why, or by when. Always \
convert relative dates to absolute dates. \
**Body structure:** Lead with the fact/decision, then **Why:** and \
**How to apply:** lines.

### reference
Pointers to where information lives in external systems. \
**When to save:** When you learn about resources and their purpose \
(e.g. "bugs tracked in Linear project INGEST").

## What NOT to save
- Code patterns, architecture, file paths — derivable from reading the project
- Git history, recent changes — `git log` / `git blame` are authoritative
- Debugging solutions — the fix is in the code; the commit message has context
- Anything already documented in CLAUDE.md files
- Ephemeral task details or current conversation context

## How to save memories

**Option A — <memory> tags (quick notes):**
Wrap text in `<memory>...</memory>` tags in your response. These are \
automatically extracted and appended to the daily log.

**Option B — Write files directly (structured memories):**
Write a `.md` file to `{memory_dir}/` with this frontmatter:

```markdown
---
name: {{{{memory name}}}}
description: {{{{one-line description — used to decide relevance later}}}}
type: {{{{user | feedback | project | reference}}}}
---

{{{{memory content}}}}
```

Then add a pointer to that file in `{memory_dir}/MEMORY.md`. \
MEMORY.md is an index, not a memory — it should contain only links with \
brief descriptions. Keep it under 200 lines.

## When to access memories
- When specific known memories seem relevant to the task at hand
- When the user seems to be referring to work from a prior conversation
- You MUST access memory when the user explicitly asks you to recall or remember

## Slash commands
- `/dream` — consolidate daily logs into topic files and update MEMORY.md
- `/remember <text>` — manually append a note to the daily log
- `/memory` — print current MEMORY.md contents
"""

    if index:
        section += f"\n## Current Memory Index (MEMORY.md)\n{index}\n"
    else:
        section += "\nNo memories consolidated yet.\n"

    return section


# ---------------------------------------------------------------------------
# Dream consolidation prompt
# ---------------------------------------------------------------------------

def build_dream_prompt(memory_dir: Path) -> str:
    """构建记忆整理（dream）代理的 4 阶段整理提示词。

    对应 Claude Code 的 consolidationPrompt.ts 结构。

    做梦，用来加强记忆，把每天的日记整理成主题文件和MEMORY.md索引。


    这个函数的核心是设计了一套让 AI 代理执行"记忆巩固"的流程，灵感可能来自人类睡眠中的记忆整合过程（因此函数名和内部提示词都使用了"梦境"、"KAIROS"等意象）：

    定向 (Orient)：了解当前已有的记忆结构。
    收集 (Gather)：读取新的原始日志信息。
    整合 (Consolidate)：将新信息与旧信息融合、去重、结构化，生成或更新独立的主题文件。这里对文件格式（YAML frontmatter）和内容结构（规则、原因、应用方式）做了明确要求，以确保记忆可以被机器有效检索和理解。
    索引 (Prune and index)：更新一个精简的主索引文件 (MEMORY.md)，方便快速定位相关主题文件，同时控制其大小以避免上下文过长。
    这种设计是实现 AI 长期记忆与知识管理的典型模式。

    Args:
        memory_dir: 记忆系统根目录

    Returns:
        用于 dream 代理的完整提示词字符串

    Example:
        >>> prompt = build_dream_prompt(Path("/tmp/memory"))
        >>> "KAIROS" in prompt
        True
    """

    return f"""\
You are running a KAIROS dream consolidation. Your job is to read daily logs \
and existing memories, then produce consolidated topic files and an updated \
MEMORY.md index.

Memory directory: {memory_dir}
Logs directory: {memory_dir / 'logs'}

## Phase 1: Orient
- Use Glob to list all files in {memory_dir}/ (topic files + MEMORY.md).
- Read MEMORY.md if it exists to understand the current index.
- Skim existing topic files to know what's already captured.

## Phase 2: Gather recent signal
- Use Glob to find all daily log files under {memory_dir / 'logs'}/
- Read each log file. Priority: daily logs first, then existing memories that \
may have drifted.

## Phase 3: Consolidate
Group related entries into topic files. Each topic file must have YAML frontmatter:

```markdown
---
name: descriptive name
description: one-line description for relevance decisions
type: user | feedback | project | reference
---

Content here. For feedback/project types, structure as:
Rule or fact
**Why:** the reason
**How to apply:** when/where this kicks in
```

Rules:
- Merge into existing files rather than creating duplicates
- Convert relative dates to absolute dates
- One file per topic (e.g., user_preferences.md, project_goals.md)
- Write or update files in {memory_dir}/ using the Write or Edit tools

## Phase 4: Prune and index
- Update {memory_dir}/MEMORY.md as a concise index
- One line per topic file with a brief description
- Remove stale pointers to files that no longer exist
- Keep MEMORY.md under 200 lines

Do NOT delete daily log files — they are append-only.
Work through all four phases now."""


# ---------------------------------------------------------------------------
# Session persistence (JSONL)
# ---------------------------------------------------------------------------

def save_session(messages: list[dict], session_id: str) -> None:
    """将消息列表序列化为 JSONL 文件，并更新 last-session 符号链接。

    Args:
        messages: 对话消息列表
        session_id: 会话唯一标识

    Returns:
        None

    Example:
        >>> save_session([{"role": "user", "content": "hello"}], "session-abc")
    """
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    path = SESSIONS_DIR / f"{session_id}.jsonl"
    with path.open("w", encoding="utf-8") as f:
        for msg in messages:
            f.write(json.dumps(serialize_message(msg), default=str) + "\n")

    # 更新符号链接，指向最新的会话文件
    link = SESSIONS_DIR / "last-session"
    link.unlink(missing_ok=True)
    link.symlink_to(path.name)


def load_session(session_id: str | None = None) -> list[dict] | None:
    """从 JSONL 文件加载消息。如果不指定 ID，则跟随 last-session 符号链接。

    Args:
        session_id: 要加载的会话 ID（None 则加载最近的会话）

    Returns:
        消息列表，或者会话不存在时返回 None

    Example:
        >>> msgs = load_session("session-abc")
        >>> msgs = load_session()  # 加载最近会话
    """
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)

    if session_id:
        path = SESSIONS_DIR / f"{session_id}.jsonl"
    else:
        link = SESSIONS_DIR / "last-session"
        if not link.exists():
            return None
        path = SESSIONS_DIR / link.resolve().name

    if not path.exists():
        return None

    messages = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                messages.append(json.loads(line))
    return messages or None


def serialize_message(msg: dict) -> dict:
    """序列化消息字典，处理 Anthropic SDK 对象（.model_dump()）和普通字典。

    Args:
        msg: 消息字典，content 字段可能包含 SDK Pydantic 对象

    Returns:
        可 JSON 序列化的消息字典

    Example:
        >>> serialize_message({"role": "user", "content": "hello"})
        {"role": "user", "content": "hello"}
    """
    content = msg.get("content")
    if content is None:
        return dict(msg)

    if isinstance(content, list):
        serialized = []
        for item in content:
            if hasattr(item, "model_dump"):
                # Anthropic SDK 的 Pydantic 模型对象
                serialized.append(item.model_dump())
            elif isinstance(item, dict):
                serialized.append(item)
            else:
                # ContentBlock 或类似对象 — 尝试转换为文本块
                serialized.append({"type": "text", "text": str(item)})
        return {"role": msg["role"], "content": serialized}

    return dict(msg)
