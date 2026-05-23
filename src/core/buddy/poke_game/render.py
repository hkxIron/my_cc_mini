"""Rich terminal rendering for Idle Adventure.

Persistent HUD + scrollable message area + animations.

本模块负责游戏的终端渲染输出，包括：
- 伙伴精灵图（sprite）的状态帧动画
- HUD 面板（属性条、位置信息、NPC 列表）
- 消息缓冲区（带时间戳的滚动消息区域）
- 各类游戏动画（探索、旅行、对话、使用物品、休息、抽卡等）
- 信息展示面板（属性、背包、技能、徽章、地图）
- 游戏结束结算画面
"""
from __future__ import annotations

import os
import random
import shutil
import sys
import time

from rich.columns import Columns
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich import box

from .types import (
    Badge, GameSession, Item, Skill, NPC,
    BADGE_COLORS, GAME_STAT_NAMES,
)
from .badges import ALL_BADGES, badge_progress
from .world import LOCATIONS, REGIONS, REGION_ORDER


# ---------------------------------------------------------------------------
# Sprite states — determines which frame and expression
# ---------------------------------------------------------------------------

# 精灵图状态常量
SPRITE_IDLE = "idle"
SPRITE_EXPLORE = "explore"
SPRITE_BATTLE = "battle"
SPRITE_REST = "rest"
SPRITE_TALK = "talk"
SPRITE_HURT = "hurt"

# Tick counter for idle animation (incremented each redraw)
# 空闲动画帧计数器，每次重绘递增
_idle_tick = 0


def _get_sprite_lines(session: GameSession, state: str = SPRITE_IDLE) -> list[str]:
    """
    根据当前状态获取伙伴精灵图的文本行。

    不同状态使用不同的帧率和表情修改规则：
    - idle: 缓慢循环帧
    - explore: 快速循环帧
    - battle: 交替攻击帧，附带攻击特效
    - rest: 静态帧，眼睛替换为 "-" 表示睡眠
    - talk: 固定在互动帧
    - hurt: 眼睛替换为 "x" 表示受伤

    Args:
        session: 当前游戏会话
        state: 精灵图状态（SPRITE_IDLE/EXPLORE/BATTLE/REST/TALK/HURT）

    Returns:
        精灵图的文本行列表

    Example:
        >>> lines = _get_sprite_lines(session, SPRITE_IDLE)
        >>> len(lines)
        4
    """
    global _idle_tick
    _idle_tick += 1

    try:
        from ..sprites import render_sprite
        from ..types import CompanionBones
        bones = CompanionBones(
            rarity="common",
            species=session.companion_species,
            eye=session.companion_eye,
            hat=session.companion_hat,
            shiny=False,
        )

        # 根据状态选择不同的帧率和帧索引
        if state == SPRITE_IDLE:
            # Cycle through frames slowly
            frame = (_idle_tick // 2) % 3
        elif state == SPRITE_EXPLORE:
            frame = (_idle_tick % 3)  # fast cycling
        elif state == SPRITE_BATTLE:
            frame = (_idle_tick % 2)  # alternating attack frames
        elif state == SPRITE_REST:
            frame = 0  # static, eyes closed handled below
        elif state == SPRITE_TALK:
            frame = 1  # engaged frame
        else:
            frame = 0

        lines = render_sprite(bones, frame=frame)

        # Modify sprite based on state（根据状态修改精灵图外观）
        if state == SPRITE_REST:
            # Replace eyes with - for sleeping（睡眠时眼睛替换为横线）
            lines = [line.replace(session.companion_eye, "-") for line in lines]
        elif state == SPRITE_BATTLE:
            # Add battle effect（战斗状态添加攻击特效符号）
            if _idle_tick % 2 == 0:
                lines[-1] = lines[-1].rstrip() + "  *"
            else:
                lines[-1] = lines[-1].rstrip() + " **"
        elif state == SPRITE_HURT:
            # 受伤状态眼睛替换为 x
            lines = [line.replace(session.companion_eye, "x") for line in lines]

        return lines
    except Exception:
        # 备用 ASCII 精灵图（导入失败时使用）
        return [
            "  .---.",
            f"  |{session.companion_eye} {session.companion_eye}|",
            "  | _ |",
            "  '---'",
        ]


# ---------------------------------------------------------------------------
# HUD
# ---------------------------------------------------------------------------

def _stat_bar(value: int, max_val: int, width: int = 12) -> str:
    """
    生成属性条的文本表示（使用方块字符）。

    Args:
        value: 当前值
        max_val: 最大值（用于计算填充比例）
        width: 属性条总宽度（字符数）

    Returns:
        由填充和空白方块组成的属性条字符串

    Example:
        >>> _stat_bar(50, 100, 10)
        '█████░░░░░'
    """
    filled = min(width, max(0, value * width // max(max_val, 1)))
    return "█" * filled + "░" * (width - filled)


def render_hud(session: GameSession, console: Console,
               sprite_state: str = SPRITE_IDLE) -> None:
    """
    渲染持久化 HUD（抬头显示）面板。

    显示内容包括：伙伴精灵图、属性条、当前位置、徽章进度、抽奖券、NPC 列表。

    Args:
        session: 当前游戏会话
        console: Rich Console 实例
        sprite_state: 精灵图当前状态

    Example:
        >>> render_hud(session, console, SPRITE_IDLE)
    """
    sprite_lines = _get_sprite_lines(session, sprite_state)

    hp = session.stats.get("HP", 0)
    hp_color = "red" if hp < 30 else ("yellow" if hp < 60 else "green")
    stats_text = Text()
    stats_text.append(f" HP  {_stat_bar(hp, 200)} {hp}\n", style=hp_color)
    stats_text.append(f" ATK {_stat_bar(session.stats.get('ATK', 0), 60)} {session.stats.get('ATK', 0)}\n", style="cyan")
    stats_text.append(f" DEF {_stat_bar(session.stats.get('DEF', 0), 60)} {session.stats.get('DEF', 0)}\n", style="cyan")
    stats_text.append(f" SPD {_stat_bar(session.stats.get('SPD', 0), 60)} {session.stats.get('SPD', 0)}\n", style="cyan")
    stats_text.append(f" LCK {_stat_bar(session.stats.get('LCK', 0), 60)} {session.stats.get('LCK', 0)}\n", style="cyan")

    loc_name = session.location.name if session.location else "???"
    region = session.location.region if session.location else "???"
    owned, total = badge_progress(session)

    from .world import get_location_npcs
    local_npcs = get_location_npcs(loc_name)
    npc_str = ", ".join(n.name for n in local_npcs) if local_npcs else "-"

    info_text = Text()
    info_text.append(f" ⌂ {loc_name}\n", style="bold green")
    info_text.append(f"   {region}\n", style="dim")
    info_text.append(f" ☆ 徽章 {owned}/{total}\n")
    info_text.append(f" ✦ 券 {session.tickets}\n", style="yellow")
    info_text.append(f" ☺ NPC {npc_str}\n", style="dim")

    sprite_text = Text()
    for line in sprite_lines:
        sprite_text.append(f"  {line}\n")

    cols = Columns([sprite_text, stats_text, info_text], padding=(0, 2))
    title = f" {session.companion_name} the {session.companion_species} "
    mood_icon = "♥" if session.mood > 60 else ("∼" if session.mood > 30 else "☹")
    subtitle = f" 心情:{mood_icon}{session.mood} | 回合:{session.turn_count} "

    console.print(Panel(
        cols,
        title=f"[bold]{title}[/bold]",
        subtitle=f"[dim]{subtitle}[/dim]",
        border_style="cyan",
        box=box.ROUNDED,
    ))


# ---------------------------------------------------------------------------
# Message box — scrollable area below HUD
# ---------------------------------------------------------------------------

class MessageBuffer:
    """
    环形消息缓冲区，带时间戳和操作分隔符。

    用于管理 HUD 下方的滚动消息区域，自动裁剪过旧的消息。

    Args:
        max_size: 缓冲区最大消息条数

    Example:
        >>> buf = MessageBuffer(max_size=100)
        >>> buf.add("发现了一个宝箱！")
        >>> buf.get_recent(5)
        ['12:00:00 发现了一个宝箱！']
    """

    def __init__(self, max_size: int = 200):
        """
        初始化消息缓冲区。

        Args:
            max_size: 最大消息条数，超出后自动丢弃最旧的消息
        """
        self._messages: list[str] = []
        self._max_size = max_size

    def add(self, text: str) -> None:
        """
        添加一条带时间戳的消息。

        Args:
            text: 消息文本

        Example:
            >>> buf.add("获得了生命草")
        """
        ts = time.strftime("%H:%M:%S")
        self._messages.append(f"[dim]{ts}[/dim] {text}")
        # 超出容量时裁剪旧消息
        if len(self._messages) > self._max_size:
            self._messages = self._messages[-self._max_size:]

    def add_action(self, action: str, detail: str = "") -> None:
        """
        添加一条操作分隔行（用横线分隔不同操作段落）。

        Args:
            action: 操作名称（如"探索"、"战斗"）
            detail: 操作详情

        Example:
            >>> buf.add_action("探索", "林间小径")
        """
        ts = time.strftime("%H:%M:%S")
        label = f"{action} {detail}".strip()
        # Build separator: ─── 探索 林间小径 ───────────
        sep = f"─── {label} "
        sep += "─" * max(1, 40 - len(sep))
        self._messages.append(f"\n[bold cyan]{ts}[/bold cyan] [dim]{sep}[/dim]")
        if len(self._messages) > self._max_size:
            self._messages = self._messages[-self._max_size:]

    def get_recent(self, n: int = 15) -> list[str]:
        """
        获取最近 n 条消息。

        Args:
            n: 要获取的消息条数

        Returns:
            最近的消息列表

        Example:
            >>> buf.get_recent(3)
            ['...', '...', '...']
        """
        return self._messages[-n:]

    def render(self, console: Console, max_lines: int = 0) -> None:
        """
        将最近的消息渲染为面板输出到终端。

        根据终端高度自动计算可显示的行数。

        Args:
            console: Rich Console 实例
            max_lines: 最大显示行数（0 表示自动计算）

        Example:
            >>> buf.render(console)
        """
        term_h = shutil.get_terminal_size((80, 24)).lines
        # 减去 HUD 占用的行数，计算可用行数
        available = max_lines or max(5, term_h - 14)
        recent = self.get_recent(available)
        if not recent:
            console.print(Panel("[dim]等待冒险开始...[/dim]",
                                border_style="dim", box=box.ROUNDED))
            return
        content = "\n".join(recent)
        console.print(Panel(content, border_style="dim", box=box.ROUNDED))


# Global message buffer instance（全局消息缓冲区单例）
message_buffer = MessageBuffer()


def msg(text: str) -> None:
    """
    向全局消息缓冲区添加一条消息。

    Args:
        text: 消息文本

    Example:
        >>> msg("获得了 HP+10")
    """
    message_buffer.add(text)


def msg_action(action: str, detail: str = "") -> None:
    """
    向全局消息缓冲区添加一条操作分隔行。

    Args:
        action: 操作名称
        detail: 操作详情

    Example:
        >>> msg_action("探索", "古树之心")
    """
    message_buffer.add_action(action, detail)


def clear_and_redraw(session: GameSession, console: Console,
                      sprite_state: str = SPRITE_IDLE) -> None:
    """
    清屏后重新绘制 HUD 和消息区域。

    使用 ANSI 转义码清屏以确保跨平台兼容性。

    Args:
        session: 当前游戏会话
        console: Rich Console 实例
        sprite_state: 精灵图当前状态

    Example:
        >>> clear_and_redraw(session, console, SPRITE_EXPLORE)
    """
    # Use ANSI escape codes instead of os.system("clear") for compatibility
    # 使用 ANSI 转义码清屏（比 os.system("clear") 兼容性更好）
    sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()
    render_hud(session, console, sprite_state)
    message_buffer.render(console)


# ---------------------------------------------------------------------------
# Banner
# ---------------------------------------------------------------------------

_BANNER = r"""
  ___ ____  _     _____
 |_ _|  _ \| |   | ____|
  | || | | | |   |  _|
  | || |_| | |___| |___
 |___|____/|_____|_____|
     _       ____  _     _______ _   _ _____ _   _ ____  _____
    / \     |  _ \| |   | ____\ | \ | |_   _| | | |  _ \| ____|
   / _ \    | | | | |   |  _|  |  \| | | | | | | | |_) |  _|
  / ___ \ _ | |_| | |___| |___ | |\  | | | | |_| |  _ <| |___
 /_/   \_(_)|____/|_____|_____||_| \_| |_|  \___/|_| \_\_____|
"""


def render_game_banner(name: str, species: str, console: Console) -> None:
    """
    渲染游戏开始横幅。

    Args:
        name: 伙伴名称
        species: 伙伴种族
        console: Rich Console 实例

    Example:
        >>> render_game_banner("皮卡", "电鼠", console)
    """
    console.print(Panel(
        f"[bold cyan]{_BANNER}[/bold cyan]\n"
        f"  [bold]{name}[/bold] the [italic]{species}[/italic] 开始了冒险！",
        border_style="cyan",
        box=box.DOUBLE,
    ))


# ---------------------------------------------------------------------------
# Explore animation (writes to message buffer)
# ---------------------------------------------------------------------------

# 探索动画帧文本模板
_EXPLORE_FRAMES = [
    "{name} 正在四处张望 @_@",
    "{name} 翻开了一块石头...",
    "{name} 钻进了灌木丛...",
    "{name} 发现了什么痕迹!",
    "{name} 小心翼翼地前进...",
]


def render_explore_animation(name: str, console: Console) -> None:
    """
    渲染探索动画（随机选取 3 帧逐步显示）。

    Args:
        name: 伙伴名称
        console: Rich Console 实例

    Example:
        >>> render_explore_animation("皮卡", console)
    """
    frames = [f.format(name=name) for f in _EXPLORE_FRAMES]
    for frame in random.sample(frames, min(3, len(frames))):
        console.print(f"  [dim]{frame}[/dim]")
        time.sleep(0.4)


# ---------------------------------------------------------------------------
# Travel animation
# ---------------------------------------------------------------------------

def render_travel_animation(name: str, dest: str, console: Console) -> None:
    """
    渲染移动旅行动画（逐步显示路径点）。

    Args:
        name: 伙伴名称
        dest: 目的地名称
        console: Rich Console 实例

    Example:
        >>> render_travel_animation("皮卡", "古树之心", console)
    """
    steps = ["·", "··", "···", "····"]
    for i, step in enumerate(steps):
        pad = "  " * (i + 1)
        console.print(f"\r  {name} {pad}{step} ➜ {dest}", end="")
        sys.stdout.flush()
        time.sleep(0.25)
    console.print()


# ---------------------------------------------------------------------------
# Talk animation
# ---------------------------------------------------------------------------

# 伙伴对话时的随机表情
_BUDDY_FACES = ["(^_^)", "(>_<)", "(o_o)", "(-_-)", "(*_*)", "(~_~)"]


def render_talk_enter(name: str, console: Console) -> None:
    """
    渲染进入对话模式的动画。

    Args:
        name: 伙伴名称
        console: Rich Console 实例

    Example:
        >>> render_talk_enter("皮卡", console)
    """
    face = random.choice(_BUDDY_FACES)
    console.print(f"  {name}  {face}  !")


def render_talk_exit(name: str, console: Console) -> None:
    """
    渲染退出对话模式的动画。

    Args:
        name: 伙伴名称
        console: Rich Console 实例

    Example:
        >>> render_talk_exit("皮卡", console)
    """
    console.print(f"  {name} (^_^)/ ~~")


# ---------------------------------------------------------------------------
# Use item animation
# ---------------------------------------------------------------------------

def render_use_item_animation(item_name: str, effect: str,
                                console: Console) -> None:
    """
    渲染使用物品的动画（闪烁的特效符号）。

    Args:
        item_name: 物品名称
        effect: 物品效果描述
        console: Rich Console 实例

    Example:
        >>> render_use_item_animation("生命草", "HP+10", console)
    """
    sparkles = ["✨", "✨✨", "✨✨✨"]
    for s in sparkles:
        console.print(f"\r  {s} 使用 {item_name}...", end="")
        sys.stdout.flush()
        time.sleep(0.2)
    console.print(f"\r  ✨ 使用 {item_name}... [bold green]{effect}[/bold green]!")


# ---------------------------------------------------------------------------
# Rest animation
# ---------------------------------------------------------------------------

def render_rest_animation(name: str, hp_gain: int, console: Console) -> None:
    """
    渲染休息恢复动画（逐步显示 ZZZ）。

    Args:
        name: 伙伴名称
        hp_gain: 恢复的 HP 值
        console: Rich Console 实例

    Example:
        >>> render_rest_animation("皮卡", 15, console)
    """
    zzz = ""
    for _ in range(3):
        zzz += "z"
        console.print(f"\r  {name} {zzz.upper()}...", end="")
        sys.stdout.flush()
        time.sleep(0.3)
    console.print(f"\r  {name} ZZZ... [green]HP+{hp_gain}[/green]!")


# ---------------------------------------------------------------------------
# Look animation
# ---------------------------------------------------------------------------

def render_look_animation(name: str, console: Console) -> None:
    """
    渲染观察环境的动画（眼睛左右转动）。

    Args:
        name: 伙伴名称
        console: Rich Console 实例

    Example:
        >>> render_look_animation("皮卡", console)
    """
    eyes = ["◉ ·", "· ◉", "◉ ◉"]
    for e in eyes:
        console.print(f"\r  {name} [{e}]", end="")
        sys.stdout.flush()
        time.sleep(0.15)
    console.print()


# ---------------------------------------------------------------------------
# Location / Narration (these now also push to message buffer)
# ---------------------------------------------------------------------------

def render_location(session: GameSession, console: Console) -> None:
    """
    渲染当前地点的详细信息面板（描述、可达路径、NPC）。

    Args:
        session: 当前游戏会话
        console: Rich Console 实例

    Example:
        >>> render_location(session, console)
    """
    loc = session.location
    if not loc:
        return
    from .world import get_location_npcs
    connections = ", ".join(loc.connections)
    local_npcs = get_location_npcs(loc.name)
    npcs = ", ".join(n.name for n in local_npcs) if local_npcs else ""

    content = f"{loc.description}"
    content += f"\n可前往: {connections}"
    if npcs:
        content += f"  |  NPC: {npcs}"
    console.print(Panel(content, title=f"[bold]{loc.name}[/bold]", border_style="green"))


def render_narration(text: str, console: Console) -> None:
    """
    渲染叙事文本面板并同步记录到消息缓冲区。

    Args:
        text: 叙事文本
        console: Rich Console 实例

    Example:
        >>> render_narration("一阵清风拂过...", console)
    """
    console.print(Panel(text, border_style="blue", box=box.ROUNDED))
    msg(text)


# ---------------------------------------------------------------------------
# Stats / Inventory / Skills / Badges / Map (info commands)
# ---------------------------------------------------------------------------

def render_game_stats(session: GameSession, console: Console) -> None:
    """
    渲染属性详情表格（含属性条可视化）。

    Args:
        session: 当前游戏会话
        console: Rich Console 实例

    Example:
        >>> render_game_stats(session, console)
    """
    table = Table(title=f"{session.companion_name} 的属性", box=box.SIMPLE_HEAVY)
    table.add_column("属性", style="bold")
    table.add_column("值", justify="right")
    table.add_column("", width=20)
    for stat in GAME_STAT_NAMES:
        val = session.stats.get(stat, 0)
        if stat == "HP":
            bar_len = min(20, max(0, val * 20 // 200))
            clr = "red" if val < 30 else ("yellow" if val < 60 else "green")
            bar = f"[{clr}]" + "█" * bar_len + "░" * (20 - bar_len) + f"[/{clr}]"
            table.add_row(stat, f"[{clr}]{val}[/{clr}]", bar)
        else:
            bar_len = min(20, val * 20 // 60)
            bar = "[cyan]" + "█" * bar_len + "░" * (20 - bar_len) + "[/cyan]"
            table.add_row(stat, str(val), bar)
    table.add_row("", "", "")
    table.add_row("[bold]心情[/bold]", str(session.mood), "")
    table.add_row("[bold]抽奖券[/bold]", str(session.tickets), "")
    console.print(table)


def render_inventory(items: list[Item], console: Console) -> None:
    """
    渲染背包物品列表表格。

    Args:
        items: 物品列表
        console: Rich Console 实例

    Example:
        >>> render_inventory(session.inventory, console)
    """
    if not items:
        console.print("[dim]背包空空如也。[/dim]")
        return
    table = Table(title="\U0001f392 背包", box=box.SIMPLE)
    table.add_column("#", width=3)
    table.add_column("物品", style="bold")
    table.add_column("稀有度")
    table.add_column("效果", style="cyan")
    rarity_colors = {"common": "dim", "uncommon": "green", "rare": "blue",
                     "epic": "magenta", "legendary": "yellow"}
    for i, item in enumerate(items, 1):
        c = rarity_colors.get(item.rarity, "dim")
        table.add_row(str(i), item.name, f"[{c}]{item.rarity}[/{c}]", item.effect)
    console.print(table)


def render_skills(skills: list[Skill], console: Console) -> None:
    """
    渲染已学技能列表表格。

    Args:
        skills: 技能列表
        console: Rich Console 实例

    Example:
        >>> render_skills(session.skills, console)
    """
    if not skills:
        console.print("[dim]还没有学会任何技能。[/dim]")
        return
    table = Table(title="⚔ 技能", box=box.SIMPLE)
    table.add_column("#", width=3)
    table.add_column("技能", style="bold")
    table.add_column("威力", justify="right")
    table.add_column("元素")
    elem_colors = {"fire": "red", "water": "blue", "earth": "yellow",
                   "wind": "green", "shadow": "magenta", "light": "white"}
    for i, skill in enumerate(skills, 1):
        c = elem_colors.get(skill.element, "dim")
        table.add_row(str(i), skill.name, str(skill.power), f"[{c}]{skill.element}[/{c}]")
    console.print(table)


def render_badges(badges: list[Badge], console: Console) -> None:
    """
    渲染徽章收集进度面板（按等级分组显示已有和未知徽章）。

    Args:
        badges: 已拥有的徽章列表
        console: Rich Console 实例

    Example:
        >>> render_badges(session.badges, console)
    """
    owned_ids = {b.badge_id for b in badges}
    owned, total = len(owned_ids), len(ALL_BADGES)
    console.print(f"\n[bold]☆ 徽章 {owned}/{total}[/bold]\n")
    for tier, label in [("green", "● 普通"), ("purple", "◆ 珍贵"),
                         ("red", "♦ 稀有"), ("gold", "★ 传说")]:
        color = BADGE_COLORS.get(tier, "dim")
        parts = []
        for bid, badge in ALL_BADGES.items():
            if badge.tier != tier:
                continue
            if bid in owned_ids:
                parts.append(f"[{color} bold]◉ {badge.name}[/{color} bold]")
            else:
                parts.append(f"[dim]○ ???[/dim]")
        console.print(f"  [{color}][{label}][/{color}] {' '.join(parts)}")
    console.print()


def render_map(session: GameSession, console: Console) -> None:
    """
    渲染世界地图面板（ASCII 艺术风格，高亮当前位置）。

    Args:
        session: 当前游戏会话
        console: Rich Console 实例

    Example:
        >>> render_map(session, console)
    """
    cur = session.location.name if session.location else ""

    def _n(name: str) -> str:
        """根据是否为当前位置返回不同的格式化文本。"""
        if name == cur:
            return f"[bold green on dark_green] {name} [/bold green on dark_green]"
        return f"[dim]{name}[/dim]"

    L = _n  # shorthand
    map_text = (
        f"  [bold yellow]-- 幽暗森林 --[/bold yellow]                    [bold blue]-- 水晶洞穴 --[/bold blue]\n"
        f"\n"
        f"  {L('林间小径')} ─┬─ {L('古树之心')}        {L('入口大厅')} ─┬─ {L('矿脉通道')}\n"
        f"              │         │                  │              │\n"
        f"        {L('蘑菇洼地')}    {L('精灵泉')}        {L('地底湖')} ─┴─ {L('晶体殿堂')}\n"
        f"              │              ↑                  │\n"
        f"              └──────────────┼──────────────────┤\n"
        f"                             │                  │\n"
        f"  [bold red]-- 风暴山脉 --[/bold red]                    [bold cyan]-- 深海遗迹 --[/bold cyan]\n"
        f"\n"
        f"  {L('山脚营地')}                            {L('沉船残骸')}\n"
        f"        │                                    │\n"
        f"  {L('悬崖小径')}                            {L('珊瑚迷宫')}\n"
        f"        │                                    │\n"
        f"  {L('云端平台')}                            {L('海神祭坛')}\n"
        f"        │                                    │\n"
        f"  {L('山顶神殿')}                            {L('深渊裂隙')}\n"
        f"                                             │\n"
        f"                                   ┌─────────┘\n"
        f"                                   │\n"
        f"  [bold magenta]-- 机械废墟 --[/bold magenta]                    [bold yellow]-- 星光圣殿 --[/bold yellow]\n"
        f"\n"
        f"  {L('废弃工厂')} ─── {L('数据中心')}        {L('前厅')} ─┬─ {L('星图室')}\n"
        f"                         │                │         │\n"
        f"                   {L('能量核心')}        {L('命运之池')}    {L('王座大厅')}\n"
        f"                         │                │              │\n"
        f"                   {L('控制室')} ─────── ┘   └──────────┘\n"
    )

    console.print(Panel(map_text, title="[bold]世界地图[/bold]", border_style="cyan"))


# ---------------------------------------------------------------------------
# Draw (gacha) animation
# ---------------------------------------------------------------------------

# 抽卡动画使用的循环颜色
_GACHA_COLORS = ["red", "yellow", "green", "cyan", "magenta", "blue"]


def render_draw_animation(badge: Badge, is_new: bool, refund: int,
                           console: Console) -> None:
    """
    渲染扭蛋抽卡动画。

    先播放旋转符号动画（速度递减），然后展示结果。
    新徽章会用醒目面板展示，重复徽章仅显示一行退款信息。

    Args:
        badge: 抽到的徽章
        is_new: 是否为新获得的徽章
        refund: 重复时退还的券数
        console: Rich Console 实例

    Example:
        >>> render_draw_animation(badge, True, 0, console)
    """
    color = BADGE_COLORS.get(badge.tier, "dim")
    tier_labels = {"green": "普通", "purple": "珍贵", "red": "稀有", "gold": "传说"}
    tier_label = tier_labels.get(badge.tier, "???")

    # 旋转动画（速度递减，营造悬念感）
    symbols = ["♠", "♣", "♥", "♦", "★", "☆"]
    for i in range(10):
        c = _GACHA_COLORS[i % len(_GACHA_COLORS)]
        s = symbols[i % len(symbols)]
        speed = 0.06 + i * 0.03  # 逐渐减速
        console.print(f"\r  [{c}]  {s}  抽卡中... {s}  [/{c}]", end="")
        sys.stdout.flush()
        time.sleep(speed)
    console.print()

    if is_new:
        # 新徽章：醒目的双线框面板展示
        console.print(Panel(
            f"[{color} bold]★ 新徽章！★[/{color} bold]\n"
            f"[{color} bold]{badge.name}[/{color} bold]\n"
            f"[dim]{badge.description}[/dim]\n"
            f"效果: [{color}]{badge.effect}[/{color}]  "
            f"等级: [{color}]{tier_label}[/{color}]",
            border_style=color, box=box.DOUBLE,
        ))
        msg(f"★ 新徽章: {badge.name} ({badge.effect})")
    else:
        # 重复徽章：简单提示退款
        console.print(f"  [{color}]{badge.name}[/{color}] [dim]— 已拥有！退还 {refund} 券[/dim]")
        msg(f"重复徽章: {badge.name}, 退还 {refund} 券")


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------

def render_event_prompt(text: str, console: Console) -> None:
    """
    渲染交互事件的提示面板（带超时提示）。

    Args:
        text: 事件提示文本
        console: Rich Console 实例

    Example:
        >>> render_event_prompt("你的伙伴受伤了，怎么办？", console)
    """
    console.print(Panel(
        text + "\n\n[dim](60秒内回复，或留空跳过)[/dim]",
        title="[bold yellow]⚠ Buddy 需要你！[/bold yellow]",
        border_style="yellow", box=box.ROUNDED,
    ))


def render_event_result(text: str, console: Console) -> None:
    """
    渲染事件结果文本并记录到消息缓冲区。

    Args:
        text: 事件结果描述
        console: Rich Console 实例

    Example:
        >>> render_event_result("你治愈了伙伴，它恢复了精神！", console)
    """
    console.print(f"  [italic]{text}[/italic]")
    msg(f"[事件] {text}")


# ---------------------------------------------------------------------------
# Game Over
# ---------------------------------------------------------------------------

def render_game_over(session: GameSession, saved: dict, log_path: str | None,
                      console: Console) -> None:
    """
    渲染游戏结束结算画面。

    显示冒险统计数据和 Roguelike 存档保留结果。

    Args:
        session: 结束时的游戏会话
        saved: roguelike_save 返回的保留物品字典
        log_path: 冒险日志文件路径（可为 None）
        console: Rich Console 实例

    Example:
        >>> render_game_over(session, saved, "/path/to/log.txt", console)
    """
    console.print()
    console.print(Panel("[bold]冒险结束！[/bold]", border_style="cyan", box=box.DOUBLE))

    stats_lines = [
        f"  回合: {session.turn_count}",
        f"  属性: " + ", ".join(f"{k}={session.stats.get(k, 0)}" for k in GAME_STAT_NAMES),
        f"  道具: {len(session.inventory)}  技能: {len(session.skills)}  徽章: {badge_progress(session)[0]}/{badge_progress(session)[1]}",
    ]
    for line in stats_lines:
        console.print(line)

    console.print("\n[bold]Roguelike 结算:[/bold]")
    saved_something = False
    if saved.get("items"):
        console.print(f"  [green]✓[/green] 道具: {', '.join(i.name for i in saved['items'])}")
        saved_something = True
    if saved.get("skills"):
        console.print(f"  [green]✓[/green] 技能: {', '.join(s.name for s in saved['skills'])}")
        saved_something = True
    if saved.get("badges"):
        console.print(f"  [green]✓[/green] 徽章: {', '.join(b.name for b in saved['badges'])}")
        saved_something = True
    if saved.get("tickets", 0) > 0:
        console.print(f"  [green]✓[/green] 抽奖券: {saved['tickets']}")
        saved_something = True
    if saved.get("stat_changes"):
        for stat, amount in saved["stat_changes"].items():
            console.print(f"  [green]✓[/green] 永久属性: {stat}+{amount}")
            saved_something = True
    if not saved_something:
        console.print("  [dim]这次运气不太好...[/dim]")
    if log_path:
        console.print(f"\n  [dim]日志: {log_path}[/dim]")
    console.print()
