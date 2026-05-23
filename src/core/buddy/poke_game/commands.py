"""Game command parser — rule-based, Chinese/English bilingual.

All commands are hardcoded. This module only parses and dispatches;
actual logic lives in loop.py and other modules.

本模块实现游戏命令的解析与自动补全功能：
- 支持中英文双语命令别名映射
- 基于 prompt_toolkit 的命令和参数自动补全
- 底部工具栏状态显示
- 帮助文本定义
"""
from __future__ import annotations

from typing import Any, TYPE_CHECKING

from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.document import Document

if TYPE_CHECKING:
    from .types import GameSession

# ---------------------------------------------------------------------------
# Command aliases (Chinese → canonical English)
# ---------------------------------------------------------------------------

# 命令别名字典：将中英文输入映射到标准英文命令
_ALIASES: dict[str, str] = {
    # Movement
    "go": "go", "前往": "go", "去": "go", "move": "go",
    # Look
    "look": "look", "观察": "look", "查看": "look",
    # Explore
    "explore": "explore", "探索": "explore",
    # Talk
    "talk": "talk", "对话": "talk", "说话": "talk", "chat": "talk",
    # Use item
    "use": "use", "使用": "use",
    # Draw gacha
    "draw": "draw", "抽卡": "draw", "抽奖": "draw",
    # Inventory
    "bag": "bag", "背包": "bag", "inventory": "bag",
    # Skills
    "skills": "skills", "技能": "skills",
    # Stats
    "stats": "stats", "属性": "stats", "status": "stats",
    # Badges
    "badges": "badges", "徽章": "badges",
    # Map
    "map": "map", "地图": "map",
    # Rest
    "rest": "rest", "休息": "rest",
    # Help
    "help": "help", "帮助": "help",
    # Quit
    "quit": "quit", "退出": "quit", "exit": "quit",
}

# 特殊短语触发器：匹配到这些文本时自动触发战斗
_BATTLE_TRIGGERS = ["让我们去战斗吧", "let's battle", "battle", "fight", "战斗"]

# Commands with descriptions for autocomplete (shown to user)
# 命令提示列表，用于自动补全时的显示
COMMAND_HINTS: list[tuple[str, str]] = [
    ("explore",  "探索当前位置"),
    ("go",       "前往其他地点"),
    ("look",     "查看当前位置"),
    ("talk",     "和伙伴聊天"),
    ("use",      "使用道具"),
    ("draw",     "抽卡(5券)"),
    ("bag",      "查看背包"),
    ("skills",   "查看技能"),
    ("stats",    "查看属性"),
    ("badges",   "查看徽章"),
    ("map",      "查看地图"),
    ("rest",     "休息恢复HP"),
    ("help",     "帮助"),
    ("quit",     "退出游戏"),
]


def parse_game_command(raw: str) -> tuple[str, str]:
    """
    解析用户原始输入，返回标准化的命令和参数。

    将用户输入的中英文命令解析为 (canonical_command, args) 元组。
    支持战斗触发短语、中文别名、单词命令等多种输入方式。

    Args:
        raw: 用户的原始输入字符串

    Returns:
        元组 (command, args)，其中：
        - command: 标准英文命令名，或 "unknown"/"empty"/"battle"
        - args: 命令参数字符串

    Example:
        >>> parse_game_command("前往 古树之心")
        ('go', '古树之心')
        >>> parse_game_command("探索")
        ('explore', '')
        >>> parse_game_command("let's battle")
        ('battle', '')
    """
    text = raw.strip()
    if not text:
        return ("empty", "")

    # 检查是否包含战斗触发短语
    for trigger in _BATTLE_TRIGGERS:
        if trigger in text.lower():
            return ("battle", "")

    # 按空格分割为命令词 + 参数
    parts = text.split(None, 1)
    cmd_word = parts[0]
    args = parts[1] if len(parts) > 1 else ""

    # 尝试将第一个词匹配为已知命令别名
    canonical = _ALIASES.get(cmd_word)
    if canonical:
        return (canonical, args)

    # Try matching the whole input as an alias (for single-word Chinese commands)
    # 尝试将整个输入作为单词命令匹配（适用于中文单字命令如"探索"）
    canonical = _ALIASES.get(text)
    if canonical:
        return (canonical, "")

    return ("unknown", text)


# ---------------------------------------------------------------------------
# prompt_toolkit completer
# ---------------------------------------------------------------------------

class GameCompleter(Completer):
    """
    基于 prompt_toolkit 的游戏命令自动补全器。

    支持命令名补全和上下文相关的参数补全（如地点名称、物品名称）。

    Args:
        session_getter: 可调用对象，返回当前 GameSession 或 None

    Example:
        >>> completer = GameCompleter(session_getter=get_session)
    """

    def __init__(self, session_getter: Any = None):
        """
        初始化补全器。

        Args:
            session_getter: 获取当前游戏会话的回调函数
        """
        self._session_getter = session_getter

    def get_completions(self, document: Document, complete_event):
        """
        根据当前输入内容生成补全建议。

        Args:
            document: prompt_toolkit 的 Document 对象，包含当前输入
            complete_event: 补全事件对象

        Yields:
            Completion 对象，包含补全文本和元信息
        """
        text = document.text_before_cursor.lstrip()
        parts = text.split(None, 1)

        if len(parts) <= 1:
            # 补全命令本身
            query = text.lower()
            for cmd, desc in COMMAND_HINTS:
                if cmd.startswith(query):
                    yield Completion(cmd, start_position=-len(text),
                                     display_meta=desc)
            # Also suggest Chinese aliases
            # 同时建议中文别名
            for alias, canonical in _ALIASES.items():
                if alias == canonical:
                    continue  # skip English duplicates（跳过英文重复项）
                if alias.startswith(query) and query:
                    desc = next((d for c, d in COMMAND_HINTS if c == canonical), "")
                    yield Completion(alias, start_position=-len(text),
                                     display_meta=desc)
        else:
            # 补全命令参数
            cmd_word = parts[0]
            arg_text = parts[1] if len(parts) > 1 else ""
            canonical = _ALIASES.get(cmd_word, "")

            session = self._session_getter() if self._session_getter else None
            if not session:
                return

            if canonical == "go":
                # 建议当前地点的可达连接
                if session.location:
                    for loc_name in session.location.connections:
                        if loc_name.startswith(arg_text) or not arg_text:
                            yield Completion(loc_name, start_position=-len(arg_text))

            elif canonical == "use":
                # 建议背包中的物品
                for item in session.inventory:
                    if item.name.startswith(arg_text) or not arg_text:
                        yield Completion(item.name, start_position=-len(arg_text),
                                         display_meta=item.effect)


# ---------------------------------------------------------------------------
# Bottom toolbar
# ---------------------------------------------------------------------------

def game_toolbar(session_getter: Any) -> str:
    """
    生成底部工具栏文本，显示关键游戏状态信息。

    Args:
        session_getter: 获取当前游戏会话的回调函数

    Returns:
        格式化的工具栏文本字符串，包含 HP、属性、抽奖券、徽章进度等信息

    Example:
        >>> game_toolbar(get_session)
        ' HP:100 | ATK:10 DEF:10 SPD:10 LCK:10 | 券:0 | 徽章:0/32 | 回合:0'
    """
    session = session_getter() if session_getter else None
    if not session:
        return ""
    hp = session.stats.get("HP", 0)
    hp_color = "ansired" if hp < 30 else ("ansiyellow" if hp < 60 else "ansigreen")
    return (
        f" HP:{hp} | ATK:{session.stats.get('ATK',0)} "
        f"DEF:{session.stats.get('DEF',0)} SPD:{session.stats.get('SPD',0)} "
        f"LCK:{session.stats.get('LCK',0)} | "
        f"券:{session.tickets} | "
        f"徽章:{len(session.badges)}/32 | "
        f"回合:{session.turn_count}"
    )


# ---------------------------------------------------------------------------
# Help text
# ---------------------------------------------------------------------------

HELP_TEXT = """\
[bold]可用命令:[/bold]
  [cyan]explore[/cyan] / 探索     在当前位置探索（获得道具、技能、抽奖券）
  [cyan]go[/cyan] <地点> / 前往    移动到相连的地点
  [cyan]look[/cyan] / 观察        查看当前位置详情
  [cyan]talk[/cyan] / 对话           和你的伙伴聊聊天
  [cyan]use[/cyan] <物品> / 使用    使用背包中的道具
  [cyan]draw[/cyan] / 抽卡         消耗5张抽奖券抽取徽章
  [cyan]bag[/cyan] / 背包          查看物品列表
  [cyan]skills[/cyan] / 技能       查看已学技能
  [cyan]stats[/cyan] / 属性        查看HP/ATK/DEF/SPD/LCK
  [cyan]badges[/cyan] / 徽章       查看已收集的徽章 (进度X/32)
  [cyan]map[/cyan] / 地图          显示世界地图
  [cyan]rest[/cyan] / 休息         休息恢复HP (消耗1回合)
  [cyan]help[/cyan] / 帮助         显示此帮助
  [cyan]quit[/cyan] / 退出         结束游戏并保存\
"""
