"""伙伴实时动画状态管理器。

本模块驱动伙伴精灵的实时动画系统，包括：
- 空闲动画（7.5 秒循环，带眨眼效果）
- 兴奋模式（说话/抚摸时快速帧循环）
- 对话气泡生命周期（10 秒显示，3 秒淡出）

使用后台线程每 500ms 执行一次 tick，并通过 invalidate 回调
刷新 prompt_toolkit 的 bottom_toolbar。

Port of the tick-based animation system from CompanionSprite.tsx.

Drives idle animation (7.5s cycle with blink), excited mode (fast frame
cycling when speaking/petting), and speech bubble lifecycle (10s display,
3s fade). A background thread ticks every 500ms and invalidates the
prompt_toolkit app to refresh the bottom_toolbar.
"""
from __future__ import annotations

import threading
import time
from typing import Callable

from .sprites import render_face, render_sprite, sprite_frame_count
from .types import (
    RARITY_COLORS,
    RARITY_STARS,
    Companion,
    CompanionBones,
)

# Match CompanionSprite.tsx timing constants
# 动画计时常量（与 CompanionSprite.tsx 一致）
TICK_MS = 500           # 每个 tick 的间隔毫秒数
BUBBLE_SHOW = 20        # ticks (10 seconds) 气泡显示总时长（tick 数）
FADE_WINDOW = 6         # ticks (3 seconds fade) 气泡淡出窗口（tick 数）
PET_BURST_MS = 2500     # 2.5 seconds 抚摸爱心动画持续时间

# Match CompanionSprite.tsx line 23
# 空闲动画序列：0=静止帧, 1=帧1, 2=帧2, -1=眨眼
IDLE_SEQUENCE = [0, 0, 0, 0, 1, 0, 0, 0, -1, 0, 0, 2, 0, 0, 0]

# Heart animation frames — match CompanionSprite.tsx PET_HEARTS
# 爱心动画帧序列——最后一帧为淡出圆点
_H = '❤'
PET_HEARTS = [
    f'   {_H}    {_H}   ',
    f'  {_H}  {_H}   {_H}  ',
    f' {_H}   {_H}  {_H}   ',
    f'{_H}  {_H}      {_H} ',
    '·    ·   ·  ',
]


class CompanionAnimator:
    """管理伙伴精灵的实时动画状态。

    使用后台 Timer 线程每 500ms 推进一次动画 tick，
    通过 toolbar_text() 方法提供当前帧的格式化文本用于
    prompt_toolkit 的 bottom_toolbar 显示。

    调用 start() 开始 tick 循环，stop() 停止。

    Attributes:
        companion: 关联的伙伴实例

    Example:
        >>> animator = CompanionAnimator(companion)
        >>> animator.start()
        >>> text = animator.toolbar_text()
        >>> animator.stop()
    """

    def __init__(self, companion: Companion):
        """初始化动画管理器。

        Args:
            companion: 完整的伙伴实例

        Returns:
            None

        Example:
            >>> animator = CompanionAnimator(companion)
        """
        self.companion = companion
        self._tick = 0  # 当前 tick 计数
        self._timer: threading.Timer | None = None
        self._running = False
        self._invalidate: Callable[[], None] | None = None  # UI 刷新回调

        # Speech bubble state（对话气泡状态）
        self._reaction: str | None = None
        self._reaction_tick: int = 0

        # Pet state（抚摸状态）
        self._pet_tick: int | None = None

        # Bones for rendering（用于渲染的骨架数据）
        self._bones = CompanionBones(
            rarity=companion.rarity,
            species=companion.species,
            eye=companion.eye,
            hat=companion.hat,
            shiny=companion.shiny,
            stats=companion.stats,
        )

    def set_invalidate(self, fn: Callable[[], None]) -> None:
        """设置 app.invalidate 回调函数，用于触发 toolbar 刷新。

        Args:
            fn: 无参数的回调函数，调用时触发 UI 重绘

        Returns:
            None

        Example:
            >>> animator.set_invalidate(app.invalidate)
        """
        self._invalidate = fn

    def start(self) -> None:
        """启动动画 tick 循环（后台线程）。

        Args:
            无

        Returns:
            None

        Example:
            >>> animator.start()
        """
        self._running = True
        self._schedule_tick()

    def stop(self) -> None:
        """停止动画 tick 循环并取消定时器。

        Args:
            无

        Returns:
            None

        Example:
            >>> animator.stop()
        """
        self._running = False
        if self._timer:
            self._timer.cancel()
            self._timer = None

    def set_reaction(self, text: str) -> None:
        """设置对话气泡反应文本（由 observer 触发）。

        Args:
            text: 气泡中显示的文本内容

        Returns:
            None

        Example:
            >>> animator.set_reaction("Nice refactor!")
        """
        self._reaction = text
        self._reaction_tick = self._tick  # 记录气泡出现的 tick 时间

    def clear_reaction(self) -> None:
        """清除当前的对话气泡。

        Args:
            无

        Returns:
            None

        Example:
            >>> animator.clear_reaction()
        """
        self._reaction = None

    def pet(self) -> None:
        """触发抚摸/爱心动画。

        Args:
            无

        Returns:
            None

        Example:
            >>> animator.pet()
        """
        self._pet_tick = self._tick

    # -- rendering ----------------------------------------------------------

    def toolbar_text(self) -> list[tuple[str, str]]:
        """返回当前动画帧的格式化文本元组列表，用于 prompt_toolkit bottom_toolbar。

        根据当前动画状态（空闲/兴奋/抚摸）选择合适的帧，
        并组合精灵图、爱心叠加层和对话气泡。

        Args:
            无

        Returns:
            (style, text) 元组列表，每个元组描述一段带样式的文本

        Example:
            >>> tuples = animator.toolbar_text()
            >>> for style, text in tuples:
            ...     print(f"[{style}] {text}")
        """
        comp = self.companion
        color = RARITY_COLORS.get(comp.rarity, 'dim')
        stars = RARITY_STARS.get(comp.rarity, '★')

        # 判断动画状态：是否正在抚摸或说话
        petting = (self._pet_tick is not None and
                   (self._tick - self._pet_tick) * TICK_MS < PET_BURST_MS)
        speaking = self._reaction is not None
        excited = petting or speaking  # 兴奋状态：抚摸或说话时

        # Determine sprite frame
        # 确定精灵帧：兴奋模式快速循环，空闲模式按序列播放
        frame_count = sprite_frame_count(comp.species)
        if excited:
            sprite_frame = self._tick % frame_count  # 快速循环所有帧
            blink = False
        else:
            step = IDLE_SEQUENCE[self._tick % len(IDLE_SEQUENCE)]
            if step == -1:
                sprite_frame = 0  # 眨眼时使用帧 0
                blink = True
            else:
                sprite_frame = step
                blink = False

        # Render sprite lines
        lines = render_sprite(self._bones, sprite_frame)
        if blink:
            # 眨眼效果：将眼睛字符替换为横线
            lines = [line.replace(comp.eye, '-') for line in lines]

        # Heart overlay for petting
        # 抚摸时叠加爱心动画
        heart_line = None
        if petting and self._pet_tick is not None:
            pet_age = self._tick - self._pet_tick
            heart_line = PET_HEARTS[pet_age % len(PET_HEARTS)]

        # Speech bubble
        # 对话气泡生命周期管理
        bubble_lines: list[str] = []
        bubble_fading = False
        if self._reaction:
            age = self._tick - self._reaction_tick
            if age >= BUBBLE_SHOW:
                # 超过显示时长，清除气泡
                self._reaction = None
            else:
                # 判断是否进入淡出阶段
                bubble_fading = age >= BUBBLE_SHOW - FADE_WINDOW
                bubble_lines = self._wrap_bubble(self._reaction, bubble_fading)

        # Compose output: sprite on left, bubble on right
        # 组合输出：精灵图在左，气泡在右
        result: list[tuple[str, str]] = []

        shiny_tag = ' ✨' if comp.shiny else ''
        name_line = f' {comp.name} the {comp.species} {stars}{shiny_tag}'

        # Assemble sprite lines (with optional heart on top)
        # 组装精灵行（可选爱心叠加在顶部）
        sprite_lines_full = []
        if heart_line:
            sprite_lines_full.append(heart_line)
        sprite_lines_full.extend(lines)

        max_sw = max((len(l) for l in sprite_lines_full), default=12)

        # Style names（样式名称映射到 prompt_toolkit ANSI 颜色）
        s_sprite = f'fg:{_rich_to_ansi(color)}'
        s_heart = 'fg:red bold'
        s_bubble = 'fg:gray italic' if bubble_fading else f'fg:{_rich_to_ansi(color)} italic'

        total_rows = max(len(sprite_lines_full), len(bubble_lines))
        for i in range(total_rows):
            # Sprite part（精灵部分）
            if i < len(sprite_lines_full):
                sl = sprite_lines_full[i].ljust(max_sw)
                st = s_heart if (heart_line and i == 0) else s_sprite
                result.append((st, sl))
            else:
                result.append(('', ' ' * max_sw))

            # Bubble part（气泡部分）
            if i < len(bubble_lines):
                result.append(('', '  '))
                result.append((s_bubble, bubble_lines[i]))

            result.append(('', '\n'))

        # Name line（名称行）
        result.append((s_sprite, name_line))

        return result

    def _wrap_bubble(self, text: str, fading: bool) -> list[str]:
        """将文本包装为带圆角边框的对话气泡行。

        Args:
            text: 气泡内容文本
            fading: 是否处于淡出状态（影响样式但不影响内容）

        Returns:
            对话气泡的多行字符串列表（含边框）

        Example:
            >>> animator._wrap_bubble("Hello!", False)
            ['╭────────╮', '│ Hello! │', '╰────────╯']
        """
        max_w = 30
        words = text.split()
        wrapped: list[str] = []
        current = ''
        # 逐词拼接，超宽换行
        for word in words:
            if current and len(current) + 1 + len(word) > max_w:
                wrapped.append(current)
                current = word
            else:
                current = f'{current} {word}'.strip() if current else word
        if current:
            wrapped.append(current)
        if not wrapped:
            return []

        width = max(len(l) for l in wrapped)
        border = '╭' + '─' * (width + 2) + '╮'  # round corners 圆角顶部
        bottom = '╰' + '─' * (width + 2) + '╯'  # 圆角底部
        lines = [border]
        for l in wrapped:
            lines.append(f'│ {l:<{width}} │')
        lines.append(bottom)
        return lines

    def _schedule_tick(self) -> None:
        """调度下一次 tick 执行。

        递增 tick 计数器，触发 UI 刷新，并设置下一次定时器。
        使用 daemon 线程确保主程序退出时定时器自动终止。

        Args:
            无

        Returns:
            None

        Example:
            >>> animator._schedule_tick()  # 内部方法，通常不直接调用
        """
        if not self._running:
            return
        self._tick += 1
        if self._invalidate:
            try:
                self._invalidate()
            except Exception:
                pass  # invalidate 失败不应中断动画循环
        self._timer = threading.Timer(TICK_MS / 1000, self._schedule_tick)
        self._timer.daemon = True  # 守护线程：主程序退出时自动终止
        self._timer.start()


def _rich_to_ansi(color: str) -> str:
    """将 rich 库样式名称映射为 prompt_toolkit 使用的 ANSI 颜色名。

    Args:
        color: rich 样式名称（如 'dim', 'green' 等）

    Returns:
        对应的 prompt_toolkit ANSI 颜色名称

    Example:
        >>> _rich_to_ansi('green')
        'ansigreen'
        >>> _rich_to_ansi('dim')
        'gray'
    """
    mapping = {
        'dim': 'gray',
        'green': 'ansigreen',
        'blue': 'ansiblue',
        'magenta': 'ansimagenta',
        'yellow': 'ansiyellow',
        'red': 'ansired',
    }
    return mapping.get(color, color)
