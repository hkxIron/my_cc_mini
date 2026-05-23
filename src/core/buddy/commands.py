"""/buddy 命令处理模块 —— AI 伙伴宠物交互入口。

本模块实现了 /buddy 命令的所有子命令处理逻辑，包括孵化、展示、
互动、管理等功能。

Subcommands:
  /buddy          — hatch (first time) or show companion card
  /buddy pet      — pet your companion (heart animation)
  /buddy stats    — show detailed stats
  /buddy new      — hatch a new random companion
  /buddy list     — view all companions (仓库)
  /buddy select N  — switch active companion to #N
  /buddy mute     — mute companion reactions
  /buddy unmute   — unmute companion reactions
"""
from __future__ import annotations

import time
import uuid

from rich.console import Console
from rich.live import Live
from rich.text import Text
from ..llm import LLMClient

from .companion import companion_user_id, get_companion, get_all_companions, roll, roll_with_seed
from .render import render_companion_card, render_hatch_animation, render_compact_status, render_companion_list
from .storage import (
    load_active_index,
    load_companion_muted,
    save_active_index,
    save_companion_muted,
    save_new_companion,
    save_stored_companion,
)
from .types import CompanionBones, CompanionSoul

def _generate_soul(
    bones: CompanionBones,
    client: LLMClient,
    model: str,
) -> CompanionSoul:
    """调用 LLM 为伙伴生成名字和性格描述。

    根据伙伴的骨架属性（稀有度、物种、属性值等）构建 prompt，
    请求 LLM 生成一个创意名字和性格描述。

    Args:
        bones: 伙伴骨架数据，包含物种、稀有度等信息
        client: LLM 客户端实例
        model: 使用的模型名称

    Returns:
        包含 name 和 personality 的 CompanionSoul 实例

    Example:
        >>> soul = _generate_soul(bones, client, "claude-3-haiku")
        >>> print(soul.name)
        "Pixel"
    """
    stats_desc = ', '.join(f'{k}={v}' for k, v in bones.stats.items())
    shiny_note = ' This is an extremely rare SHINY companion!' if bones.shiny else ''

    prompt = (
        f'You are naming a new companion pet. It is a {bones.rarity} {bones.species} '
        f'with these stats: {stats_desc}. Its eye style is {bones.eye} and '
        f'it wears a {bones.hat} hat.{shiny_note}\n\n'
        f'Generate:\n'
        f'1. A short, creative name (1-2 words, no quotes)\n'
        f'2. A one-sentence personality description (under 80 chars)\n\n'
        f'Format your response EXACTLY as:\n'
        f'NAME: <name>\n'
        f'PERSONALITY: <personality>'
    )

    response = client.create_message(
        model=model,
        max_tokens=100,
        messages=[{'role': 'user', 'content': prompt}],
    )

    # 从响应中提取纯文本内容
    text = ""
    for block in response.content:
        if isinstance(block, dict) and block.get("type") == "text":
            text += block.get("text", "")
    text = text.strip()
    # 设置默认值，防止解析失败
    name = 'Buddy'
    personality = f'A mysterious {bones.species}.'

    # 逐行解析 LLM 的结构化响应
    for line in text.split('\n'):
        line = line.strip()
        if line.upper().startswith('NAME:'):
            name = line.split(':', 1)[1].strip()
        elif line.upper().startswith('PERSONALITY:'):
            personality = line.split(':', 1)[1].strip()

    return CompanionSoul(name=name, personality=personality)


def _hatch(client: LLMClient, console: Console, model: str) -> None:
    """执行首次孵化流程：生成骨架、调用 API 获取灵魂、保存、播放动画。

    Args:
        client: LLM 客户端实例
        console: Rich 控制台实例，用于输出
        model: 使用的模型名称

    Returns:
        None

    Example:
        >>> _hatch(client, console, "claude-3-haiku")
    """
    roll.cache_clear()  # 清除缓存以确保使用最新种子
    user_id = companion_user_id()
    r = roll(user_id)
    bones = r.bones

    console.print(f'\n[dim]Hatching your companion...[/dim]')

    try:
        soul = _generate_soul(bones, client, model)
    except Exception as e:
        console.print(f'[red]Failed to generate companion soul: {e}[/red]')
        # 生成失败时使用备用灵魂
        soul = CompanionSoul(
            name='Buddy',
            personality=f'A quiet {bones.species} who prefers actions over words.',
        )

    save_stored_companion(soul)
    render_hatch_animation(bones, soul, console)

    companion = get_companion()
    if companion:
        render_companion_card(companion, console)


def _hatch_new(client: LLMClient, console: Console, model: str) -> None:
    """孵化一个额外的随机伙伴，使用唯一随机种子。

    与 _hatch 不同的是，此方法使用 UUID 生成独立种子，
    允许用户拥有多个伙伴。

    Args:
        client: LLM 客户端实例
        console: Rich 控制台实例，用于输出
        model: 使用的模型名称

    Returns:
        None

    Example:
        >>> _hatch_new(client, console, "claude-3-haiku")
    """
    # 使用 UUID 确保每次生成不同的伙伴
    seed = f'buddy-new-{uuid.uuid4()}'
    r = roll_with_seed(seed)
    bones = r.bones

    console.print(f'\n[dim]Hatching a new companion...[/dim]')

    try:
        soul = _generate_soul(bones, client, model)
    except Exception as e:
        console.print(f'[red]Failed to generate companion soul: {e}[/red]')
        soul = CompanionSoul(
            name='Buddy',
            personality=f'A quiet {bones.species} who prefers actions over words.',
        )

    save_new_companion(soul, seed)
    render_hatch_animation(bones, soul, console)

    companion = get_companion()
    if companion:
        render_companion_card(companion, console)


def _pet_animation(console: Console) -> None:
    """播放抚摸伙伴时的爱心动画。

    模拟 CompanionSprite.tsx 中的 PET_HEARTS 效果：
    5 帧爱心上浮动画，持续约 2.5 秒，末尾带有淡出圆点效果。

    Args:
        console: Rich 控制台实例

    Returns:
        None

    Example:
        >>> _pet_animation(console)
    """
    companion = get_companion()
    if not companion:
        return

    from .sprites import render_sprite
    from .types import RARITY_COLORS

    color = RARITY_COLORS.get(companion.rarity, 'dim')
    bones = CompanionBones(
        rarity=companion.rarity, species=companion.species,
        eye=companion.eye, hat=companion.hat,
        shiny=companion.shiny, stats=companion.stats,
    )

    # Match CompanionSprite.tsx PET_HEARTS — hearts float up and fade to dots
    # 爱心上浮动画帧序列，最后一帧为淡出圆点
    H = '❤'
    pet_hearts = [
        f'   {H}    {H}   ',
        f'  {H}  {H}   {H}  ',
        f' {H}   {H}  {H}   ',
        f'{H}  {H}      {H} ',
        '·    ·   ·  ',
    ]

    # Excited mode: cycle through all sprite frames fast
    # 兴奋模式：快速循环所有精灵帧
    frame_count = len([f for f in [0, 1, 2]])

    with Live(console=console, refresh_per_second=4, transient=True) as live:
        for i, heart_line in enumerate(pet_hearts):
            sprite_lines = render_sprite(bones, frame=i % 3)
            # Build rich Text with proper styling (not markup strings)
            # 构建带样式的 Rich Text 对象（避免使用 markup 字符串导致转义问题）
            frame_text = Text()
            frame_text.append(f'  {heart_line}\n', style='bold red')
            for sl in sprite_lines:
                frame_text.append(f'  {sl}\n', style=color)
            live.update(frame_text)
            time.sleep(0.5)

    console.print(f'[dim]{companion.name} wiggles happily.[/dim]')


def handle_buddy_command(
    args: str,
    client: LLMClient,
    console: Console,
    model: str,
) -> None:
    """处理 /buddy 命令及其子命令的主入口函数。

    根据传入的子命令参数分发到对应的处理逻辑：
    - 空参数：首次孵化或展示伙伴卡片
    - pet：抚摸动画
    - stats：显示详细属性
    - new：孵化新伙伴
    - list：展示所有伙伴列表
    - select N：切换活跃伙伴
    - mute/unmute：静音/取消静音反应
    - ia：启动互动小游戏

    Args:
        args: 子命令字符串（如 "pet", "stats", "new" 等）
        client: LLM 客户端实例
        console: Rich 控制台实例
        model: 使用的模型名称

    Returns:
        None

    Example:
        >>> handle_buddy_command("pet", client, console, "claude-3-haiku")
        >>> handle_buddy_command("select 2", client, console, "claude-3-haiku")
    """
    subcmd = args.strip().lower()

    if subcmd == '':
        # 空命令：已有伙伴则展示卡片，否则执行首次孵化
        companion = get_companion()
        if companion:
            render_companion_card(companion, console)
        else:
            _hatch(client, console, model)

    elif subcmd == 'pet':
        companion = get_companion()
        if not companion:
            console.print('[dim]No companion yet. Type /buddy to hatch one![/dim]')
        else:
            _pet_animation(console)

    elif subcmd == 'stats':
        companion = get_companion()
        if not companion:
            console.print('[dim]No companion yet. Type /buddy to hatch one![/dim]')
        else:
            render_companion_card(companion, console)

    elif subcmd == 'mute':
        save_companion_muted(True)
        console.print('[dim]Companion reactions muted.[/dim]')

    elif subcmd == 'unmute':
        save_companion_muted(False)
        console.print('[dim]Companion reactions unmuted.[/dim]')

    elif subcmd == 'ia':
        from .poke_game import start_game
        start_game(client, console, model)

    elif subcmd == 'new':
        _hatch_new(client, console, model)

    elif subcmd == 'list':
        companions = get_all_companions()
        active = load_active_index()
        render_companion_list(companions, active, console)

    elif subcmd.startswith('select'):
        # 解析 "select N" 格式的子命令
        parts = subcmd.split()
        if len(parts) != 2 or not parts[1].isdigit():
            console.print('[dim]Usage: /buddy select <number> (e.g. /buddy select 2)[/dim]')
        else:
            n = int(parts[1])
            companions = get_all_companions()
            # 校验编号是否在有效范围内
            if n < 1 or n > len(companions):
                console.print(f'[dim]Invalid number. You have {len(companions)} companion(s). Use 1-{len(companions)}.[/dim]')
            else:
                idx = n - 1  # 用户输入从 1 开始，内部索引从 0 开始
                save_active_index(idx)
                comp = companions[idx]
                console.print(f'[bold]Switched to #{n}: {comp.name} the {comp.species}[/bold]')
                render_companion_card(comp, console)

    else:
        console.print(
            '[dim]Usage: /buddy [pet|stats|new|list|select N|mute|unmute|ia][/dim]'
          )
