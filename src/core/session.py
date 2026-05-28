"""会话持久化模块 — 基于 JSONL 的对话存储。

本模块实现对话会话的持久化存储，每个会话由一对文件组成：
* ``{session_id}.jsonl``  — 每行一个 JSON 消息对象
* ``{session_id}.meta.json`` — 轻量级元数据，用于快速列表展示

会话按工作目录分组存储在 ``~/.mini-claude/sessions/{sanitized_cwd}/`` 下。

Modelled after claude-code's ``src/utils/sessionStorage.ts``.
Each session is a pair of files under ``~/.mini-claude/sessions/{sanitized_cwd}/``:

* ``{session_id}.jsonl``  — one JSON object per message
* ``{session_id}.meta.json`` — lightweight metadata for fast listing
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, List

# 默认为个人用户主目录下的 ~/.mini-claude/sessions 目录
_SESSIONS_ROOT = Path.home() / ".mini-claude" / "sessions"


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------

@dataclass
class SessionMeta:
    """会话元数据，用于快速列表展示而无需加载完整消息。

    Args:
        session_id: 会话唯一标识（UUID hex）
        title: 会话标题（从首条用户消息自动生成）
        cwd: 会话关联的工作目录
        model: 使用的模型名称
        created_at: 创建时间（ISO 格式）
        updated_at: 最后更新时间（ISO 格式）
        message_count: 消息总数
        mode: 会话模式（"coordinator" 或 "normal"）

    Example:
        >>> meta = SessionMeta(session_id="abc123", title="hello",
        ...     cwd="/home/user", model="sonnet", created_at="...", updated_at="...")
    """
    session_id: str
    title: str
    cwd: str
    model: str
    created_at: str
    updated_at: str
    message_count: int = 0
    mode: str | None = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _sanitize_cwd(cwd: str) -> str:
    """将绝对路径转换为安全的目录名。

    对应 claude-code 的路径清理逻辑：将非字母数字字符替换为 ``-``，
    去除前导连字符并折叠连续连字符。追加短哈希以避免截断后冲突。

    Args:
        cwd: 原始工作目录的绝对路径

    Returns:
        安全的目录名字符串

    Example:
        >>> _sanitize_cwd("/home/user/my-project")
        "home-user-my-project"
    """
    name = re.sub(r"[^a-zA-Z0-9]", "-", cwd)
    name = re.sub(r"-+", "-", name).strip("-")
    if len(name) > 80:
        # 超长路径追加哈希以避免冲突
        h = hashlib.sha1(cwd.encode()).hexdigest()[:8]
        name = name[:80] + "-" + h
    return name


def _now_iso() -> str:
    """获取当前 UTC 时间的 ISO 格式字符串。

    Returns:
        ISO 8601 格式的时间字符串

    Example:
        >>> _now_iso()
        "2026-05-23T10:30:00+00:00"
    """
    return datetime.now(timezone.utc).isoformat()


def _serialize_content(content: Any) -> Any:
    """递归转换 Anthropic SDK Pydantic 对象为普通字典。

    处理消息内容中可能包含的 SDK 模型对象，确保可以被 JSON 序列化。

    Args:
        content: 消息内容（字符串、列表、字典或 Pydantic 对象）

    Returns:
        可 JSON 序列化的内容

    Example:
        >>> _serialize_content("hello")
        "hello"
        >>> _serialize_content([TextBlock(text="hi")])
        [{"type": "text", "text": "hi"}]
    """
    if content is None:
        return content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return [_serialize_content(item) for item in content]
    # Anthropic SDK content blocks are Pydantic BaseModel instances
    if hasattr(content, "model_dump"):
        return content.model_dump()
    if isinstance(content, dict):
        return {k: _serialize_content(v) for k, v in content.items()}
    return content


def _serialize_message(msg: dict) -> dict:
    """将消息字典转换为 JSON 安全的副本。

    对 content 字段进行深度序列化，其他字段直接复制。

    Args:
        msg: 原始消息字典

    Returns:
        可安全写入 JSON 的消息字典副本

    Example:
        >>> _serialize_message({"role": "user", "content": "hello"})
        {"role": "user", "content": "hello"}
    """
    out: dict[str, Any] = {}
    for key, val in msg.items():
        if key == "content":
            out[key] = _serialize_content(val)
        else:
            out[key] = val
    return out


def _extract_text(content: Any) -> str:
    """尽力从消息内容中提取纯文本。

    支持字符串、内容块列表和其他类型。

    Args:
        content: 消息内容（多种格式）

    Returns:
        提取出的纯文本字符串

    Example:
        >>> _extract_text("hello world")
        "hello world"
        >>> _extract_text([{"type": "text", "text": "hi"}])
        "hi"
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                parts.append(block.get("text", ""))
            elif hasattr(block, "text"):
                parts.append(getattr(block, "text", ""))
        return " ".join(parts)
    return str(content)


# ---------------------------------------------------------------------------
# SessionStore
# ---------------------------------------------------------------------------

class SessionStore:
    """会话 JSONL 持久化管理器。

    负责单个会话的消息追加写入、元数据维护，以及
    会话的列表和加载操作（通过类方法）。

    Args:
        cwd: 关联的工作目录
        model: 使用的模型名称
        session_id: 会话 ID（None 则自动生成 UUID）
        mode: 会话模式

    Example:
        >>> store = SessionStore(cwd="/home/user/proj", model="sonnet")
        >>> store.append_message({"role": "user", "content": "hello"})
    """

    def __init__(self, cwd: str, model: str,
                 session_id: str | None = None,
                 mode: str | None = None):
        """初始化会话存储，创建必要的目录结构。"""
        self.session_id = session_id or uuid.uuid4().hex # uuid.uuid4().hex 生成一个随机的 32 位十六进制字符串（如 "a3f8b2c1d4e5..."), .hex去掉了其中的横线
        self.cwd = cwd
        self.model = model
        self.mode = mode
        self._dir = _SESSIONS_ROOT / _sanitize_cwd(cwd)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._jsonl_path = self._dir / f"{self.session_id}.jsonl"
        self._meta_path = self._dir / f"{self.session_id}.meta.json"
        self._message_count = 0
        self._title: str = ""  # session的标题

    # -- writing -----------------------------------------------------------

    def append_message(self, message: dict) -> None:
        """持久化一条消息（追加到 JSONL 文件）。

        同时自动从首条用户消息生成会话标题，并更新元数据文件。

        Args:
            message: 要持久化的消息字典

        Returns:
            None

        Example:
            >>> store.append_message({"role": "user", "content": "hello"})
        """
        safe_dt = _serialize_message(message)
        safe_dt["_ts"] = _now_iso()  # 添加时间戳字段
        with open(self._jsonl_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(safe_dt, ensure_ascii=False) + "\n")
        self._message_count += 1

        # 从首条用户消息自动生成标题
        if not self._title and message.get("role") == "user":
            self._title = _generate_title(message.get("content", ""))

        self._save_meta()

    def _save_meta(self) -> None:
        """保存会话元数据到 JSON 文件。

        Returns:
            None

        Example:
            >>> store._save_meta()
        """
        now = _now_iso()
        meta = SessionMeta(
            session_id=self.session_id,
            title=self._title or "(untitled)",
            cwd=self.cwd,
            model=self.model,
            created_at=getattr(self, "_created_at", now),
            updated_at=now,
            message_count=self._message_count,
            mode=self.mode,
        )
        if not hasattr(self, "_created_at"):
            self._created_at = now
        with open(self._meta_path, "w", encoding="utf-8") as fh:
            json.dump(asdict(meta), fh, ensure_ascii=False)

    # -- reading (class methods) -------------------------------------------

    @classmethod
    def load_messages(cls, session_id: str, cwd: str) -> list[dict]:
        """从磁盘读取指定会话的所有消息。

        Args:
            session_id: 会话 ID
            cwd: 工作目录

        Returns:
            消息字典列表（去除了内部时间戳字段）

        Example:
            >>> msgs = SessionStore.load_messages("abc123", "/home/user/proj")
        """
        d = _SESSIONS_ROOT / _sanitize_cwd(cwd)
        path = d / f"{session_id}.jsonl"
        if not path.exists():
            return []
        messages: list[dict] = []
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                obj.pop("_ts", None)  # 移除内部时间戳字段
                messages.append(obj)
        return messages

    @classmethod
    def list_sessions(cls, cwd: str) -> list[SessionMeta]:
        """列出指定工作目录的所有可用会话，按最近更新排序。

        Args:
            cwd: 工作目录

        Returns:
            按 updated_at 倒序排列的 SessionMeta 列表

        Example:
            >>> sessions = SessionStore.list_sessions("/home/user/proj")
        """
        directory: Path = _SESSIONS_ROOT / _sanitize_cwd(cwd)
        if not directory.exists():
            return []
        results: list[SessionMeta] = []
        for meta_file in directory.glob("*.meta.json"):
            try:
                with open(meta_file, encoding="utf-8") as fh:
                    data = json.load(fh)
                results.append(SessionMeta(**data))
            except Exception:
                continue
        results.sort(key=lambda m: m.updated_at, reverse=True)
        return results

    @classmethod
    def load_session(cls, session_id: str, cwd: str) -> tuple[SessionMeta | None, list[dict]]:
        """加载指定会话的元数据和消息。

        Args:
            session_id: 会话 ID
            cwd: 工作目录

        Returns:
            (元数据, 消息列表) 的元组

        Example:
            >>> meta, msgs = SessionStore.load_session("abc123", "/home/user/proj")
        """
        d = _SESSIONS_ROOT / _sanitize_cwd(cwd)
        meta_path = d / f"{session_id}.meta.json"
        meta = None
        if meta_path.exists():
            with open(meta_path, encoding="utf-8") as fh:
                meta = SessionMeta(**json.load(fh))
        messages:List[dict]= cls.load_messages(session_id, cwd)
        return meta, messages


# ---------------------------------------------------------------------------
# Title generation
# ---------------------------------------------------------------------------

def _generate_title(content: Any) -> str:
    """从首条用户消息内容生成简短标题。

    截取前 80 个字符，在单词边界处断行。

    Args:
        content: 消息内容（字符串或内容块列表）

    Returns:
        生成的标题字符串（最长 80 字符 + 省略号）

    Example:
        >>> _generate_title("帮我写一个 Python 函数来处理 JSON 数据")
        "帮我写一个 Python 函数来处理 JSON 数据"
    """
    text = _extract_text(content).strip()
    if not text:
        return "(untitled)"
    # 在单词边界处截断
    if len(text) <= 80:
        return text
    truncated = text[:80]
    last_space = truncated.rfind(" ")
    if last_space > 40:
        truncated = truncated[:last_space]
    return truncated + "…"
