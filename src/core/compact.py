"""
上下文压缩模块 — 通过摘要总结旧消息以释放 token 预算。

当对话历史接近模型的上下文窗口限制时，本模块负责将早期消息
压缩为结构化摘要，保留关键信息的同时大幅减少 token 占用。

模仿 claude-code 的 ``src/services/compact/compact.ts`` 实现。

主要组件：
- estimate_tokens: 估算消息列表的 token 数
- should_compact: 判断是否需要自动压缩
- CompactService: 上下文压缩服务类
"""

from __future__ import annotations

from typing import Any
from .llm import LLMClient

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# 每个 token 大约对应的字符数（粗略估算）
CHARS_PER_TOKEN = 4
# 后备压缩阈值（无真实使用数据时的默认值）
COMPACT_THRESHOLD_TOKENS = 100_000  # fallback threshold (no real usage data)
# 压缩时至少保留的最近消息数量
MIN_RECENT_MESSAGES = 6             # always keep at least this many messages
# 压缩时至少保留的最近上下文 token 数
MIN_RECENT_TOKENS = 10_000          # keep at least this many tokens of recent context
# 压缩摘要的最大输出 token 数
COMPACT_MAX_OUTPUT_TOKENS = 4096
# 自动压缩的缓冲 token 数（对应官方 autoCompact.ts）
AUTOCOMPACT_BUFFER_TOKENS = 13_000  # matches official autoCompact.ts

# Model context windows (tokens).  First match wins.
_CONTEXT_WINDOWS: list[tuple[str, int]] = [
    ("claude-opus-4-6", 1_000_000),
    ("claude-opus-4-5", 1_000_000),
    ("claude-opus-4",   200_000),
    ("claude-sonnet-4-6", 1_000_000),
    ("claude-sonnet-4-5", 1_000_000),
    ("claude-sonnet-4", 200_000),
    ("claude-sonnet",   200_000),
    ("claude-3-7-sonnet", 200_000),
    ("claude-3-5-sonnet", 200_000),
    ("claude-haiku-4-5", 200_000),
    ("claude-3-5-haiku", 200_000),
]
_DEFAULT_CONTEXT_WINDOW = 200_000


def _context_window_for_model(model: str) -> int:
    """
    根据模型名称查找其上下文窗口大小。

    使用前缀匹配，按 _CONTEXT_WINDOWS 列表顺序查找第一个匹配项。

    Args:
        model: 模型名称字符串

    Returns:
        模型的上下文窗口 token 数；未匹配到则返回默认值 200,000

    Example:
        >>> _context_window_for_model("claude-opus-4-5-20250101")
        1000000
        >>> _context_window_for_model("unknown-model")
        200000
    """
    model_lower = model.lower()
    for prefix, window in _CONTEXT_WINDOWS:
        if prefix in model_lower:
            return window
    return _DEFAULT_CONTEXT_WINDOW


def _auto_compact_threshold(model: str) -> int:
    """
    计算自动压缩的触发阈值。

    公式：context_window - max_output_reserve - buffer（对应官方实现）。

    Args:
        model: 模型名称字符串

    Returns:
        触发自动压缩的 token 阈值

    Example:
        >>> _auto_compact_threshold("claude-sonnet-4")
        147000  # 200000 - 40000 - 13000
    """
    cw = _context_window_for_model(model)
    # 为摘要输出预留空间（最多 20000 或上下文窗口的 1/5）
    max_out_reserve = min(20_000, cw // 5)
    return cw - max_out_reserve - AUTOCOMPACT_BUFFER_TOKENS


COMPACT_PROMPT = """\
Please provide a detailed summary of our conversation so far.  This summary \
will *replace* the earlier messages to free up context space, so it must \
preserve every detail needed to continue the work seamlessly.

Structure your response with these sections:

## Primary Request
What the user is trying to accomplish overall.

## Key Technical Concepts
Important technical details, patterns, frameworks, or constraints established.

## Files and Code
Key files discussed or modified, with brief notes on what was done to each.

## Errors and Fixes
Any errors encountered and how they were resolved.

## Current Work
What was being worked on most recently and its current status.

## Pending Tasks
Outstanding work items or next steps that have not yet been completed.

Focus on preserving information that will be needed to continue the work.  \
Be specific — include file paths, function names, error messages, and \
concrete decisions rather than vague summaries.\
"""

COMPACT_SYSTEM = "You are a conversation summarizer. Produce a structured, detailed summary following the user's requested format."


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _text_of(content: Any) -> str:
    """
    从消息内容中提取纯文本。

    支持多种内容格式：纯字符串、内容块列表（含 text、tool_result、tool_use 等类型）、
    以及带 text/input 属性的对象。

    Args:
        content: 消息的 content 字段，可能是 str、list 或其他类型

    Returns:
        提取出的纯文本字符串

    Example:
        >>> _text_of("hello")
        'hello'
        >>> _text_of([{"type": "text", "text": "world"}])
        'world'
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                # 处理 text block、tool_result、tool_use 等字典类型
                parts.append(block.get("text", ""))
                parts.append(block.get("content", "") if isinstance(block.get("content"), str) else "")
                parts.append(str(block.get("input", "")))
            elif hasattr(block, "text"): # 处理带 text 属性的对象
                parts.append(getattr(block, "text", ""))
            elif hasattr(block, "input"): # 处理带 input 属性的对象（如 tool_use）
                parts.append(str(getattr(block, "input", "")))
        return " ".join(parts)
    return str(content) if content else ""


def estimate_tokens(messages: list[dict]) -> int:
    """
    粗略估算消息列表的 token 数。

    使用简单的字符数除以 CHARS_PER_TOKEN 进行估算。

    Args:
        messages: 消息字典列表，每条消息包含 "content" 字段

    Returns:
        估算的 token 数量

    Example:
        >>> estimate_tokens([{"content": "hello world"}])  # 11 chars / 4
        2
    """
    total_chars = 0
    for msg in messages:
        total_chars += len(_text_of(msg.get("content", "")))
    return total_chars // CHARS_PER_TOKEN


def should_compact(messages: list[dict], model: str | None = None,
                   last_input_tokens: int | None = None) -> bool:
    """
    判断对话是否需要自动压缩。

    优先使用 API 返回的实际 token 数（last_input_tokens）进行判断，
    如果不可用则使用基于字符的粗略估算。

    Args:
        messages: 当前对话消息列表
        model: 模型名称，用于查找上下文窗口大小
        last_input_tokens: 上次 API 响应返回的实际输入 token 数

    Returns:
        True 表示需要压缩，False 表示无需压缩

    Example:
        >>> should_compact([{"content": "short"}], model="claude-sonnet-4")
        False
    """
    if last_input_tokens and model:
        return last_input_tokens >= _auto_compact_threshold(model)
    return estimate_tokens(messages) > COMPACT_THRESHOLD_TOKENS


# ---------------------------------------------------------------------------
# Message splitting
# ---------------------------------------------------------------------------

def _split_recent(messages: list[dict]) -> tuple[list[dict], list[dict]]:
    """
    将消息列表拆分为（待摘要的历史消息, 需保留的近期消息）。

    从消息列表末尾向前遍历，累积近期消息直到同时满足 MIN_RECENT_MESSAGES
    和 MIN_RECENT_TOKENS 两个条件。不会拆分 tool_use / tool_result 配对。

    Args:
        messages: 完整的对话消息列表

    Returns:
        二元组 (history_to_summarise, recent_to_keep)

    Example:
        >>> history, recent = _split_recent(messages)
        >>> len(recent) >= MIN_RECENT_MESSAGES
        True
    """
    if len(messages) <= MIN_RECENT_MESSAGES:
        return [], list(messages)

    keep_start = len(messages)
    kept_tokens = 0
    kept_msgs = 0

    # 从后往前遍历，累积满足最小保留条件的消息
    for i in range(len(messages) - 1, -1, -1):
        kept_tokens += len(_text_of(messages[i].get("content", ""))) // CHARS_PER_TOKEN
        kept_msgs += 1
        keep_start = i

        if kept_msgs >= MIN_RECENT_MESSAGES and kept_tokens >= MIN_RECENT_TOKENS:
            break

    # 不拆分 tool_use 和对应的 tool_result 配对。
    # 如果 keep_start 落在一个纯 tool_results 的 user 消息上，
    # 则需要包含前面的 assistant 消息（其中包含 tool_use）。
    if keep_start > 0:
        msg = messages[keep_start]
        content = msg.get("content", "")
        if ( msg.get("role") == "user" and isinstance(content, list)
                and all(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)
            ):
            keep_start -= 1

    history = messages[:keep_start]
    recent = messages[keep_start:]
    return history, recent


# ---------------------------------------------------------------------------
# Compact service
# ---------------------------------------------------------------------------

class CompactService:
    """
    对话上下文压缩服务。

    通过调用 LLM API 对早期对话消息生成结构化摘要，
    将摘要替换原始消息以释放 token 空间。

    Example:
        >>> service = CompactService(client=llm_client, model="claude-sonnet-4")
        >>> new_msgs, summary = service.compact(messages, system_prompt)
    """

    def __init__(self, client: LLMClient, model: str, effort: str | None = None):
        """
        初始化压缩服务。

        Args:
            client: LLM 客户端实例，用于发送摘要请求
            model: 使用的模型名称
            effort: 可选的推理努力级别（用于支持的模型）
        """
        self._client = client
        self._model = model
        self._effort = effort

    def compact(
        self,
        messages: list[dict],
        system_prompt: str,
        custom_instructions: str = "",
    ) -> tuple[list[dict], str]:
        """
        压缩对话消息并返回新消息列表和摘要文本。

        将消息列表拆分为历史部分和近期部分，对历史部分生成摘要，
        然后构建新的消息列表：[user: 摘要] [assistant: 确认] [近期消息...]

        Args:
            messages: 当前完整的对话消息列表
            system_prompt: 当前系统提示词（用于上下文参考）
            custom_instructions: 附加的自定义摘要指令

        Returns:
            二元组 (new_messages, summary_text)，其中 new_messages 是压缩后的
            消息列表，summary_text 是生成的摘要文本

        Example:
            >>> new_msgs, summary = service.compact(messages, "You are...")
            >>> len(new_msgs) < len(messages)
            True
        """
        history, recent = _split_recent(messages)

        if not history:
            # 没有需要压缩的历史消息
            return list(messages), "(nothing to compact)"

        # 构建压缩请求的提示词
        prompt = COMPACT_PROMPT
        if custom_instructions:
            prompt += f"\n\nAdditional instructions: {custom_instructions}"

        # 从历史消息中移除图片/文档以节省 token
        cleaned = _strip_media(history)
        cleaned.append({"role": "user", "content": prompt})

        # 确保消息列表以 user 角色开头（API 要求）
        if cleaned and cleaned[0].get("role") != "user":
            cleaned.insert(0, {"role": "user", "content": "(conversation start)"})

        # 确保角色严格交替（API 要求）
        cleaned = _fix_alternation(cleaned)

        response = self._client.create_message(
            model=self._model,
            max_tokens=COMPACT_MAX_OUTPUT_TOKENS,
            system=COMPACT_SYSTEM,
            messages=cleaned,
            effort=self._effort,
        )

        # 从响应中提取摘要文本
        summary_text = ""
        for block in response.content:
            if isinstance(block, dict) and block.get("type") == "text":
                summary_text += block.get("text", "")
            elif hasattr(block, "text"):
                summary_text += block.text

        if not summary_text.strip():
            summary_text = "(compact produced empty summary)"

        # 构建压缩后的新消息列表
        new_messages: list[dict] = [
            {
                "role": "user",
                "content": (
                    "[This is a summary of the conversation so far — "
                    "the original messages have been compacted to save context space.]\n\n"
                    + summary_text
                ),
            },
            {
                "role": "assistant",
                "content": (
                    "Understood. I've reviewed the conversation summary above and I'm "
                    "ready to continue from where we left off. What would you like to "
                    "work on next?"
                ),
            },
        ]
        # 注意：这里最近的消息并不压缩
        new_messages.extend(recent)

        return new_messages, summary_text


# ---------------------------------------------------------------------------
# Media stripping
# ---------------------------------------------------------------------------

def _strip_media(messages: list[dict]) -> list[dict]:
    """
    移除消息中的图片和文档，替换为文本占位符。

    在压缩历史消息前调用，避免将大量二进制数据发送给摘要模型。

    Args:
        messages: 原始消息列表

    Returns:
        消息的副本，其中 image/document 类型的内容块被替换为 [image]/[document] 占位符

    Example:
        >>> msgs = [{"role": "user", "content": [{"type": "image", "source": {...}}]}]
        >>> stripped = _strip_media(msgs)
        >>> stripped[0]["content"][0]
        {"type": "text", "text": "[image]"}
    """
    out: list[dict] = []
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, list):
            new_blocks: list[Any] = []
            for block in content:
                if isinstance(block, dict):
                    btype = block.get("type", "")
                    if btype == "image":
                        new_blocks.append({"type": "text", "text": "[image]"})
                    elif btype == "document":
                        new_blocks.append({"type": "text", "text": "[document]"})
                    else:
                        new_blocks.append(block)
                elif hasattr(block, "type"):
                    btype = getattr(block, "type", "")
                    if btype == "image":
                        new_blocks.append({"type": "text", "text": "[image]"})
                    elif btype == "document":
                        new_blocks.append({"type": "text", "text": "[document]"})
                    elif hasattr(block, "model_dump"):
                        # Pydantic 模型对象，转换为字典
                        new_blocks.append(block.model_dump())
                    else:
                        new_blocks.append(block)
                else:
                    new_blocks.append(block)
            out.append({"role": msg["role"], "content": new_blocks})
        else:
            out.append(dict(msg))
    return out


def _fix_alternation(messages: list[dict]) -> list[dict]:
    """
    确保消息列表满足 API 要求的严格 user/assistant 交替规则。

    当相邻消息具有相同角色时，将它们合并为一条消息。
    字符串内容用换行符连接，列表内容直接拼接。

    Args:
        messages: 可能存在角色重复的消息列表

    Returns:
        修复后的消息列表，保证严格的角色交替

    Example:
        >>> msgs = [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}]
        >>> fixed = _fix_alternation(msgs)
        >>> len(fixed)
        1
        >>> fixed[0]["content"]
        'a\\nb'
    """
    if not messages:
        return messages
    fixed: list[dict] = [messages[0]]
    for msg in messages[1:]:
        if msg["role"] == fixed[-1]["role"]:
            # 相同角色的相邻消息需要合并
            prev_content = fixed[-1].get("content", "")
            cur_content = msg.get("content", "")
            if isinstance(prev_content, str) and isinstance(cur_content, str):
                fixed[-1]["content"] = prev_content + "\n" + cur_content
            else:
                # 将两种内容都转换为列表后拼接
                def _as_list(c: Any) -> list:
                    if isinstance(c, list):
                        return list(c)
                    return [{"type": "text", "text": str(c)}]
                fixed[-1]["content"] = _as_list(prev_content) + _as_list(cur_content)
        else:
            # 角色不同，直接添加
            fixed.append(msg)
    return fixed
