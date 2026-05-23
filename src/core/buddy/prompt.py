"""伙伴系统与系统提示词的集成模块。

本模块生成伙伴相关的系统提示词文本，用于告知主 AI 助手
伙伴的存在及交互规则，确保两者不会冲突。

Port of claude-code-main/src/buddy/prompt.ts
"""
from __future__ import annotations


def companion_intro_text(name: str, species: str) -> str:
    """生成伙伴介绍文本，用于插入到系统提示词中。

    该文本告知主 AI 助手：
    1. 有一个伙伴坐在用户输入框旁边
    2. 当用户直接称呼伙伴时，助手应保持安静
    3. 不要进行角色扮演或旁白描述

    这是 prompt.ts 中 companionIntroText() 的精确移植。

    Args:
        name: 伙伴的名字（如 "Pixel" 或 "Glitch Honker"）
        species: 伙伴的物种（如 "duck", "cat"）

    Returns:
        Markdown 格式的系统提示词片段字符串

    Example:
        >>> text = companion_intro_text("Pixel", "cat")
        >>> print(text[:20])
        '# Companion\\n\\nA smal'
    """
    return (
        f'# Companion\n\n'
        f'A small {species} named {name} sits beside the user\'s input box '
        f'and occasionally comments in a speech bubble. You\'re not {name} '
        f'— it\'s a separate watcher.\n\n'
        f'When the user addresses {name} directly (by name), its bubble will '
        f'answer. Your job in that moment is to stay out of the way: respond '
        f'in ONE line or less, or just answer any part of the message meant '
        f'for you. Don\'t explain that you\'re not {name} — they know. '
        f'Don\'t narrate what {name} might say — the bubble handles that.\n\n'
        f'IMPORTANT: Never write actions like "*stays quiet*", "*watches*", '
        f'"*lets {name} respond*" or any roleplay narration. If the message '
        f'is entirely for {name} (or "{name.split()[0]}" for short) and has '
        f'nothing for you, just respond with a single period: `.`'
    )
