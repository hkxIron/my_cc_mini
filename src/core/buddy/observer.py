"""伙伴观察者模块——在每轮对话后生成伙伴反应。

本模块实现了伙伴的"旁观评论"功能，有两种工作模式：
1. 普通模式：对 AI 助手的回复生成一句机智评论
2. 直接对话模式：用户按名字称呼伙伴时，伙伴用对话历史进行回复

观察者在后台线程中运行，不阻塞 REPL 主循环。
使用配置的伙伴模型。

Two modes:
1. Normal: witty one-liner reacting to Claude's response
2. Direct address: user spoke to the companion by name, companion replies
   with conversation history so it remembers recent exchanges

Runs in a background thread to avoid blocking the REPL.
Uses the configured companion model.
"""
from __future__ import annotations

import threading
from typing import Callable

from core.llm import LLMMessage

from ..llm import LLMClient
from .types import Companion

# 预览助手回复的最大字符数（过长的回复只取前 500 字符）
_MAX_RESPONSE_PREVIEW = 500
# 伙伴对话历史最大保留消息数
_MAX_CHAT_HISTORY = 20  # Keep last N messages for companion conversation


def _is_addressed(user_msg: str, companion_name: str) -> bool:
    """检查用户是否按名字直接称呼了伙伴。

    支持匹配全名（如 "Glitch Honker"）或仅首词（如 "Glitch"）。
    匹配不区分大小写。

    Args:
        user_msg: 用户输入的消息文本
        companion_name: 伙伴的完整名字

    Returns:
        True 表示用户在对伙伴说话

    Example:
        >>> _is_addressed("Hey Glitch, what do you think?", "Glitch Honker")
        True
        >>> _is_addressed("Can you fix this bug?", "Glitch Honker")
        False
    """
    msg_lower = user_msg.lower()
    # 全名匹配
    if companion_name.lower() in msg_lower:
        return True
    # 首词匹配（名字的第一个单词）
    first_name = companion_name.split()[0].lower() if companion_name else ''
    return first_name in msg_lower if first_name else False


class CompanionChat:
    """维护伙伴直接对话的会话历史。

    保持最近 N 条消息，确保伙伴在被直接对话时能记住上下文。

    Example:
        >>> chat = CompanionChat()
        >>> chat.add_user("Hey Pixel!")
        >>> chat.add_assistant("Quack!")
        >>> len(chat.get_messages())
        2
    """

    def __init__(self):
        """初始化空的对话历史。

        Args:
            无

        Returns:
            None

        Example:
            >>> chat = CompanionChat()
        """
        self._messages: list[dict[str, str]] = []

    def add_user(self, text: str) -> None:
        """添加一条用户消息到对话历史。

        Args:
            text: 用户消息文本

        Returns:
            None

        Example:
            >>> chat.add_user("What's up?")
        """
        self._messages.append({'role': 'user', 'content': text})
        self._trim()

    def add_assistant(self, text: str) -> None:
        """添加一条伙伴回复到对话历史。

        Args:
            text: 伙伴回复文本

        Returns:
            None

        Example:
            >>> chat.add_assistant("Not much, just vibing.")
        """
        self._messages.append({'role': 'assistant', 'content': text})
        self._trim()

    def get_messages(self) -> list[dict[str, str]]:
        """获取当前对话历史的副本。

        Args:
            无

        Returns:
            消息字典列表（每个元素含 role 和 content 键）

        Example:
            >>> msgs = chat.get_messages()
            >>> msgs[0]['role']
            'user'
        """
        return list(self._messages)

    def _trim(self) -> None:
        """裁剪对话历史，保持不超过最大长度。

        Args:
            无

        Returns:
            None

        Example:
            >>> chat._trim()  # 内部方法，自动在 add_* 后调用
        """
        if len(self._messages) > _MAX_CHAT_HISTORY:
            # 保留最近的 N 条消息
            self._messages = self._messages[-_MAX_CHAT_HISTORY:]


# Module-level chat history — persists across turns within a session
# 模块级对话历史——在同一会话内跨轮次持久化
_companion_chat = CompanionChat()


def fire_companion_observer(
    last_assistant_msg: str,
    companion: Companion,
    client: LLMClient,
    callback: Callable[[str], None],
    model: str,
    user_msg: str = '',
) -> None:
    """启动后台线程生成伙伴反应。

    如果用户按名字称呼了伙伴，则生成带对话历史上下文的直接回复。
    否则，生成对 AI 助手回复的无状态单行评论。

    反应通过 callback 回调传递给调用方（通常设置到 animator 的气泡中）。
    所有错误被静默吞没，因为伙伴反应是非关键功能。

    Args:
        last_assistant_msg: AI 助手最近一次的回复文本
        companion: 完整的伙伴实例
        client: LLM 客户端实例
        callback: 接收生成的反应文本的回调函数
        model: 使用的模型名称
        user_msg: 用户的原始输入（用于判断是否直接对话）

    Returns:
        None（异步执行，通过 callback 返回结果）

    Example:
        >>> def on_reaction(text):
        ...     print(f"Companion says: {text}")
        >>> fire_companion_observer("Here's the fix...", companion, client, on_reaction, "model")
    """
    # 判断用户是否在直接对伙伴说话
    addressed = _is_addressed(user_msg, companion.name) if user_msg else False

    def _run():
        try:
            # Describe stats with scale so the model understands their meaning
            # 将属性值转换为描述性文本，帮助模型理解属性含义
            def _describe(name: str, val: int) -> str:
                level = 'very low' if val < 20 else 'low' if val < 40 else 'moderate' if val < 60 else 'high' if val < 80 else 'very high'
                return f'{name}={val}/100 ({level})'

            stats_desc = ', '.join(
                _describe(s, companion.stats.get(s, 50))
                for s in ('DEBUGGING', 'PATIENCE', 'CHAOS', 'WISDOM', 'SNARK')
            )

            # 构建伙伴的系统提示词，定义其身份、性格和行为规则
            system_prompt = (
                f'You are {companion.name}, a small {companion.species} '
                f'({companion.rarity} rarity) who sits beside a coding terminal.\n'
                f'Your personality: {companion.personality}\n\n'
                f'Your stats (each 0-100, these MUST shape how you talk):\n'
                f'{stats_desc}\n\n'
                f'How stats affect your behavior:\n'
                f'- DEBUGGING: High = give technical insights, Low = clueless about code\n'
                f'- PATIENCE: High = calm and supportive, Low = easily frustrated\n'
                f'- CHAOS: High = random and unpredictable, Low = orderly and steady\n'
                f'- WISDOM: High = thoughtful and deep, Low = naive and simple\n'
                f'- SNARK: High = sarcastic and witty, Low = earnest and sweet\n\n'
                f'IMPORTANT: Always reply in the same language the user is using. '
                f'If they write in Chinese, reply in Chinese. If English, reply in English. '
                f'You are playful but never hostile or rude. '
                f'You can be teased and should play along with humor.'
            )

            if addressed:
                # Direct conversation — use chat history
                # 直接对话模式：使用对话历史实现多轮交互
                _companion_chat.add_user(user_msg)

                response: LLMMessage = client.create_message(
                    model=model,
                    max_tokens=80,
                    system=(
                        f'{system_prompt}\n\n'
                        f'Reply as {companion.name} in ONE short sentence (under 60 characters). '
                        f'Be punchy and in-character. No rambling. '
                        f'No quotes around your response, no actions like *does something*.'
                    ),
                    messages=_companion_chat.get_messages(),
                )
                reaction = _extract_text(response).strip()
                if reaction:
                    # 将伙伴回复加入对话历史以维持上下文连续性
                    _companion_chat.add_assistant(reaction)
                    callback(reaction)
            else:
                # Normal mode — stateless one-liner
                # 普通模式：无状态单行评论，不保留历史
                preview = last_assistant_msg[:_MAX_RESPONSE_PREVIEW]  # 截取预览避免 token 过多
                response = client.create_message(
                    model=model,
                    max_tokens=60,
                    messages=[{
                        'role': 'user',
                        'content': (
                            f'{system_prompt}\n\n'
                            f'The AI assistant just said:\n"{preview}"\n\n'
                            f'React with a single short witty comment (under 60 chars). '
                            f'Stay in character. No quotes, no emojis, no explanation.'
                        ),
                    }],
                )
                reaction = _extract_text(response).strip()
                if reaction:
                    callback(reaction)
        except Exception:
            pass  # Non-essential — silently swallow all errors 非关键功能，静默吞没所有错误

    # 使用守护线程执行，不阻塞主循环
    thread = threading.Thread(target=_run, daemon=True)
    thread.start()


def _extract_text(response) -> str:
    """从 LLM 响应对象中提取纯文本内容。

    支持两种响应格式：字典格式和对象属性格式。

    Args:
        response: LLM 响应对象（包含 content 属性/字段）

    Returns:
        拼接后的纯文本字符串

    Example:
        >>> _extract_text(response)
        'Nice refactoring!'
    """
    parts: list[str] = []
    for block in response.content:
        if isinstance(block, dict) and block.get("type") == "text":
            # 字典格式的 content block
            parts.append(block.get("text", ""))
        elif hasattr(block, "text"):
            # 对象属性格式的 content block
            parts.append(block.text)
    return "".join(parts)
