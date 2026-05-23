"""终端渲染模块——使用 rich 库渲染伙伴卡片和动画。

本模块实现了伙伴系统的所有可视化渲染功能，包括：
- 伙伴信息卡片（属性条、精灵图、稀有度等）
- 孵化动画（蛋摇晃→裂缝→破碎→揭示）
- 紧凑状态行（用于 REPL 提示符前显示）
- 对话气泡
- 伙伴列表表格

Port of claude-code-main/src/buddy/CompanionSprite.tsx (adapted from React to rich).
"""
from __future__ import annotations

import time

from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.text import Text

from .sprites import render_face, render_sprite
from .types import (
    RARITY_COLORS,
    RARITY_STARS,
    STAT_NAMES,
    Companion,
    CompanionBones,
    CompanionSoul,
)

from rich.table import Table


def _stat_bar(value: int, width: int = 20) -> str:
    """生成属性值的文本进度条。

    使用 Unicode 方块字符渲染，实心部分表示属性值比例。

    Args:
        value: 属性值（0-100）
        width: 进度条总宽度（字符数）

    Returns:
        由实心和空心方块组成的进度条字符串

    Example:
        >>> _stat_bar(50, 10)
        '█████░░░░░'
    """
    filled = round(value / 100 * width)
    return '█' * filled + '░' * (width - filled)


def render_companion_card(companion: Companion, console: Console) -> None:
    """渲染并显示完整的伙伴信息卡片，包含精灵图、属性、性格等。

    卡片内容包括：名字、稀有度星级、精灵图 ASCII 艺术、性格描述、
    五维属性条、孵化日期。

    Args:
        companion: 完整的伙伴实例
        console: Rich 控制台实例

    Returns:
        None

    Example:
        >>> render_companion_card(companion, console)
    """
    color = RARITY_COLORS.get(companion.rarity, 'dim')
    stars = RARITY_STARS.get(companion.rarity, '★')
    shiny_tag = ' ✨ SHINY' if companion.shiny else ''

    # 生成精灵图的第一帧
    sprite_lines = render_sprite(
        CompanionBones(
            rarity=companion.rarity,
            species=companion.species,
            eye=companion.eye,
            hat=companion.hat,
            shiny=companion.shiny,
            stats=companion.stats,
        ),
        frame=0,
    )

    # Build card content
    # 构建卡片内容各行
    lines: list[str] = []
    lines.append(f'  {companion.name} the {companion.species}{shiny_tag}')
    lines.append(f'  {stars}  ({companion.rarity})')
    lines.append('')

    # Sprite（精灵图）
    for sl in sprite_lines:
        lines.append(f'  {sl}')
    lines.append('')

    # Personality（性格描述）
    lines.append(f'  "{companion.personality}"')
    lines.append('')

    # Stats（五维属性条）
    for stat in STAT_NAMES:
        val = companion.stats.get(stat, 0)
        bar = _stat_bar(val)
        lines.append(f'  {stat:<10} {bar} {val:>3}')

    # Hatched date（孵化日期）
    from datetime import datetime, timezone
    hatched = datetime.fromtimestamp(companion.hatched_at / 1000, tz=timezone.utc)
    lines.append('')
    lines.append(f'  Hatched: {hatched.strftime("%Y-%m-%d")}')

    content = '\n'.join(lines)
    panel = Panel(
        Text.from_ansi(content),
        title=f'[{color}]★ Companion ★[/{color}]',
        border_style=color,
        padding=(1, 2),
    )
    console.print(panel)


def render_hatch_animation(
    bones: CompanionBones, soul: CompanionSoul, console: Console
) -> None:
    """播放蛋孵化动画：摇晃→裂缝→破碎→揭示。

    稀有度越高，摇晃阶段越长，揭示效果越有仪式感。
    完全匹配原版 claude-code-main 的动画感觉。

    动画分为四个阶段：
    1. 摇晃（Wobble）：蛋左右摇动，速度逐渐加快
    2. 裂缝（Crack）：蛋壳出现渐进式裂痕
    3. 破碎（Shatter）：蛋壳碎裂的闪光效果
    4. 揭示（Reveal）：伙伴出现并显示信息

    Args:
        bones: 伙伴骨架数据
        soul: 伙伴灵魂数据
        console: Rich 控制台实例

    Returns:
        None

    Example:
        >>> render_hatch_animation(bones, soul, console)
    """
    color = RARITY_COLORS.get(bones.rarity, 'dim')
    stars = RARITY_STARS.get(bones.rarity, '★')

    # Wobble frames — egg rocks side to side
    # 摇晃帧：蛋左右摇动
    egg_left = [
        '            ',
        '    .--.    ',
        '   /    \\   ',
        '  |      |  ',
        '   \\    /   ',
        '    `--´    ',
    ]
    egg_center = [
        '            ',
        '     .--.   ',
        '    /    \\  ',
        '   |      | ',
        '    \\    /  ',
        '     `--´   ',
    ]
    egg_right = [
        '            ',
        '      .--. ',
        '     /    \\',
        '    |      |',
        '     \\    / ',
        '      `--´  ',
    ]

    # Crack frames — progressive damage
    # 裂缝帧：渐进式蛋壳损坏
    crack1 = [
        '            ',
        '     .--.   ',
        '    / *  \\  ',
        '   |      | ',
        '    \\    /  ',
        '     `--´   ',
    ]
    crack2 = [
        '            ',
        '     .--*   ',
        '    /*   \\  ',
        '   * *  * | ',
        '    \\*  */  ',
        '     *--´   ',
    ]
    crack3 = [
        '            ',
        '     * --*  ',
        '    *  * \\  ',
        '   * ** * * ',
        '    ** * *  ',
        '     *--*   ',
    ]

    # Rarity determines wobble count: common=2, uncommon=3, rare=4, epic=5, legendary=6
    # 稀有度决定摇晃次数：越稀有摇晃越多次，增强仪式感
    rarity_wobbles = {'common': 2, 'uncommon': 3, 'rare': 4, 'epic': 5, 'legendary': 6}
    wobble_count = rarity_wobbles.get(bones.rarity, 2)

    sprite = render_sprite(bones)
    shiny_tag = ' ✨ SHINY!' if bones.shiny else ''

    with Live(console=console, refresh_per_second=8, transient=False) as live:
        # Phase 1: Wobble — egg rocks with increasing speed
        # 阶段 1：摇晃——蛋以递增速度左右摇动
        wobble_frames = [egg_center, egg_left, egg_center, egg_right]
        for i in range(wobble_count):
            speed = max(0.15, 0.4 - i * 0.05)  # 每轮加速，最快不低于 0.15 秒
            for wf in wobble_frames:
                text = Text('\n'.join(f'  {line}' for line in wf), style='dim')
                live.update(text)
                time.sleep(speed)

        # Phase 2: Crack sequence
        # 阶段 2：裂缝序列——三帧渐进式破裂
        for crack, delay in [(crack1, 0.4), (crack2, 0.3), (crack3, 0.2)]:
            text = Text('\n'.join(f'  {line}' for line in crack), style='yellow')
            live.update(text)
            time.sleep(delay)

        # Phase 3: Shatter — brief flash
        # 阶段 3：破碎——短暂闪光效果
        shatter = [
            '            ',
            '    * * *   ',
            '   *     *  ',
            '  *  ✦  ✦  * ',
            '   *     *  ',
            '    * * *   ',
        ]
        text = Text('\n'.join(f'  {line}' for line in shatter), style='bold yellow')
        live.update(text)
        time.sleep(0.3)

        # Phase 4: Reveal — companion appears
        # 阶段 4：揭示——伙伴出现并展示信息
        reveal_lines = [f'  {line}' for line in sprite]
        reveal_lines.append('')
        reveal_lines.append(f'  {soul.name} hatched! {stars}{shiny_tag}')
        reveal_lines.append(f'  {bones.rarity.upper()} {bones.species}')
        reveal_lines.append(f'  "{soul.personality}"')
        text = Text('\n'.join(reveal_lines), style=f'bold {color}')
        live.update(text)
        time.sleep(2.0)

    console.print()  # Clean newline after animation


def render_compact_status(companion: Companion) -> str:
    """渲染伙伴的紧凑单行状态，用于 REPL 提示符前显示。

    Args:
        companion: 完整的伙伴实例

    Returns:
        包含表情、名字、物种、星级和闪光标记的单行字符串

    Example:
        >>> render_compact_status(companion)
        '  (·>) Pixel the duck ★★★ ✨'
    """
    face = render_face(
        CompanionBones(
            rarity=companion.rarity,
            species=companion.species,
            eye=companion.eye,
            hat=companion.hat,
            shiny=companion.shiny,
            stats=companion.stats,
        )
    )
    stars = RARITY_STARS.get(companion.rarity, '★')
    shiny = ' ✨' if companion.shiny else ''
    return f'  {face} {companion.name} the {companion.species} {stars}{shiny}'


def render_speech_bubble(text: str, color: str = 'dim') -> str:
    """渲染带圆角边框的对话气泡，匹配 CompanionSprite.tsx SpeechBubble 样式。

    使用 Unicode 圆角方框字符绘制边框，文本自动换行。

    Args:
        text: 气泡内容文本
        color: 颜色样式名（当前未使用，保留给调用方）

    Returns:
        多行字符串形式的对话气泡

    Example:
        >>> print(render_speech_bubble("Hello world!"))
        ╭──────────────╮
        │ Hello world! │
        ╰──────────────╯
    """
    max_width = 30
    words = text.split()
    lines: list[str] = []
    current = ''
    # 逐词拼接，超过最大宽度时换行
    for word in words:
        if current and len(current) + 1 + len(word) > max_width:
            lines.append(current)
            current = word
        else:
            current = f'{current} {word}'.strip() if current else word
    if current:
        lines.append(current)

    if not lines:
        return ''

    width = max(len(line) for line in lines)
    # Round corners: ╭ ╮ ╰ ╯ matching original's borderStyle="round"
    # 圆角边框字符
    top = '╭' + '─' * (width + 2) + '╮'
    bottom = '╰' + '─' * (width + 2) + '╯'
    body = '\n'.join(f'│ {line:<{width}} │' for line in lines)
    return f'{top}\n{body}\n{bottom}'


def render_speech_bubble_rich(
    text: str, companion: Companion, console: Console, fading: bool = False,
) -> None:
    """使用 Rich Panel 渲染带稀有度颜色的对话气泡。

    匹配 CompanionSprite.tsx SpeechBubble 样式：
    - 圆角边框（Panel 默认）
    - 稀有度对应颜色的边框
    - 斜体文本
    - 淡出时变暗

    Args:
        text: 气泡内容文本
        companion: 完整的伙伴实例（用于获取稀有度颜色）
        console: Rich 控制台实例
        fading: 是否为淡出状态（True 时文本和边框变暗）

    Returns:
        None

    Example:
        >>> render_speech_bubble_rich("Nice code!", companion, console)
    """
    color = RARITY_COLORS.get(companion.rarity, 'dim')
    border_color = 'dim' if fading else color
    text_style = 'dim italic' if fading else f'{color} italic'

    panel = Panel(
        Text(text, style=text_style),
        border_style=border_color,
        width=min(36, len(text) + 6),
        padding=(0, 1),
    )
    console.print(panel)


def render_companion_list(
    companions: list[Companion], active_index: int, console: Console
) -> None:
    """渲染所有已拥有伙伴的表格列表（仓库视图）。

    使用 Rich Table 展示每个伙伴的编号、名字、物种、稀有度、
    表情和闪光状态，活跃伙伴前标记箭头。

    Args:
        companions: 伙伴实例列表
        active_index: 当前活跃伙伴的索引（0-based）
        console: Rich 控制台实例

    Returns:
        None

    Example:
        >>> render_companion_list(companions, 0, console)
    """
    if not companions:
        console.print('[dim]No companions yet. Type /buddy to hatch one![/dim]')
        return

    table = Table(title='Companion Collection', border_style='dim', padding=(0, 1))
    table.add_column('#', style='dim', width=3)
    table.add_column('Name', min_width=12)
    table.add_column('Species', min_width=10)
    table.add_column('Rarity', min_width=10)
    table.add_column('Face', min_width=8)
    table.add_column('Shiny', width=5)

    for i, comp in enumerate(companions):
        color = RARITY_COLORS.get(comp.rarity, 'dim')
        stars = RARITY_STARS.get(comp.rarity, '★')
        face = render_face(
            CompanionBones(
                rarity=comp.rarity, species=comp.species,
                eye=comp.eye, hat=comp.hat,
                shiny=comp.shiny, stats=comp.stats,
            )
        )
        # 活跃伙伴标记为 ▶，其余为空格
        marker = '▶' if i == active_index else ' '
        shiny_mark = '✨' if comp.shiny else ''
        table.add_row(
            f'{marker}{i + 1}',
            f'[{color}]{comp.name}[/{color}]',
            comp.species,
            f'[{color}]{stars} {comp.rarity}[/{color}]',
            face,
            shiny_mark,
        )

    console.print(table)
