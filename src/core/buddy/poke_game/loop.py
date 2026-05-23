"""Main game loop for Idle Adventure (IA) — takes over the terminal when active.

Entry point: start_game() called from /buddy ia command.

本模块是 Idle Adventure 游戏的主循环，负责：
- 游戏初始化（检查伙伴、获取锁、创建会话）
- 心跳线程维持锁的活跃状态
- 命令解析与分发执行
- 探索事件处理（怪物遭遇、NPC 交互、物品/技能获取）
- 交互事件调度与响应处理
- 游戏结束时的存档与清理
"""
from __future__ import annotations

import atexit
import random
import threading
import time

from rich.console import Console

from .types import GameSession, Item, Skill, EXPLORE_TICKETS_MIN, EXPLORE_TICKETS_MAX, GUARANTEED_EXPLORE_COUNT, POST_GUARANTEE_EVENT_CHANCE
from .world import LOCATIONS, START_LOCATION, get_location, get_random_monster, get_location_npcs, BUDDY_TALK_RESPONSES
from .badges import draw_badge, badge_progress
from .lockfile import acquire_lock, release_lock, update_heartbeat
from .battle import run_battle
from .persistence import roguelike_save, restore_from_loot, save_adventure_log
from .state import (
    new_session, get_session, end_session,
    apply_stat_change, add_item, add_skill, add_tickets,
    append_log, is_alive,
)
from .events import EventScheduler, is_positive_response, apply_positive_result, apply_negative_result
from .narrator import Narrator
from .commands import parse_game_command, HELP_TEXT, GameCompleter, game_toolbar
from .render import (
    render_game_banner, render_location, render_narration,
    render_game_stats, render_inventory, render_skills, render_badges,
    render_draw_animation, render_map,
    render_event_prompt, render_event_result, render_game_over,
    render_explore_animation, render_travel_animation,
    render_talk_enter, render_talk_exit,
    render_use_item_animation, render_rest_animation,
    render_look_animation,
    clear_and_redraw, msg, msg_action, message_buffer,
    SPRITE_IDLE, SPRITE_EXPLORE, SPRITE_BATTLE, SPRITE_REST, SPRITE_TALK, SPRITE_HURT,
)


# ---------------------------------------------------------------------------
# Heartbeat thread
# ---------------------------------------------------------------------------

# 心跳线程停止信号
_heartbeat_stop = threading.Event()


def _heartbeat_loop() -> None:
    """
    心跳线程主循环，每 30 秒更新一次锁文件中的心跳时间戳。

    当 _heartbeat_stop 事件被设置时退出循环。
    """
    while not _heartbeat_stop.is_set():
        update_heartbeat()
        _heartbeat_stop.wait(30)


# ---------------------------------------------------------------------------
# Input with timeout (for interactive events)
# ---------------------------------------------------------------------------

def _input_with_timeout(prompt: str, timeout: int = 60) -> str | None:
    """
    带超时的阻塞式输入。用于交互事件的限时响应。

    在子线程中执行 input()，主线程等待指定超时时间。

    Args:
        prompt: 输入提示文本
        timeout: 超时秒数

    Returns:
        用户输入的字符串；超时或异常时返回 None

    Example:
        >>> response = _input_with_timeout("  回复> ", 60)
        >>> if response is None:
        ...     print("超时了")
    """
    result: list[str | None] = [None]

    def _read() -> None:
        try:
            result[0] = input(prompt)
        except (EOFError, KeyboardInterrupt):
            pass

    t = threading.Thread(target=_read, daemon=True)
    t.start()
    t.join(timeout)
    return result[0]


# ---------------------------------------------------------------------------
# Event processing
# ---------------------------------------------------------------------------

def _process_events(events: list[dict], session: GameSession,
                     narrator: Narrator, console: Console) -> None:
    """
    处理叙事者返回的事件列表，应用到游戏状态中。

    支持的事件类型：item（获得物品）、skill（学会技能）、stat（属性变化）、tickets（获得抽奖券）。

    Args:
        events: 事件字典列表，每个字典包含 type 和对应的数据字段
        session: 当前游戏会话
        narrator: 叙事者实例
        console: Rich Console 实例

    Example:
        >>> _process_events([{"type": "item", "name": "草药", "rarity": "common", "effect": "HP+5"}], session, narrator, console)
    """
    for event in events:
        etype = event.get("type")
        if etype == "item":
            item = Item(
                name=event.get("name", "未知物品"),
                description=event.get("description", ""),
                rarity=event.get("rarity", "common"),
                effect=event.get("effect", ""),
            )
            add_item(item)
            text = f"  ✦ 获得物品: [{item.rarity}] {item.name} ({item.effect})"
            console.print(f"  [green]✦[/green] 获得物品: [{_rarity_color(item.rarity)}]{item.name}[/{_rarity_color(item.rarity)}] ({item.effect})")
            msg(text)

        elif etype == "skill":
            skill = Skill(
                name=event.get("name", "未知技能"),
                description=event.get("description", ""),
                power=int(event.get("power", 10)),
                element=event.get("element", "light"),
            )
            add_skill(skill)
            console.print(f"  [green]✦[/green] 学会技能: [bold]{skill.name}[/bold] (威力:{skill.power}, {skill.element})")
            msg(f"  ✦ 学会技能: {skill.name} (威力:{skill.power}, {skill.element})")

        elif etype == "stat":
            stat = event.get("stat", "HP")
            amount = int(event.get("amount", 1))
            new_val = apply_stat_change(stat, amount)
            console.print(f"  [green]✦[/green] 属性变化: {stat} +{amount} → {new_val}")

        elif etype == "tickets":
            amount = int(event.get("amount", 1))
            add_tickets(amount)
            console.print(f"  [green]✦[/green] 获得抽奖券 x{amount}")


def _rarity_color(rarity: str) -> str:
    """
    根据物品稀有度返回对应的 Rich 颜色名称。

    Args:
        rarity: 稀有度字符串

    Returns:
        Rich 终端颜色名称

    Example:
        >>> _rarity_color("rare")
        'blue'
    """
    return {"common": "dim", "uncommon": "green", "rare": "blue",
            "epic": "magenta", "legendary": "yellow"}.get(rarity, "dim")


def _handle_npc_encounter(session: GameSession, console: Console) -> None:
    """
    处理当前地点的固定 NPC 遭遇事件。

    根据 NPC 的概率配置随机产生以下结果之一：
    - 赠送物品
    - 透露世界秘闻
    - 忽视玩家

    Args:
        session: 当前游戏会话
        console: Rich Console 实例

    Example:
        >>> _handle_npc_encounter(session, console)
    """
    loc_name = session.location.name if session.location else ""
    npcs = get_location_npcs(loc_name)
    if not npcs:
        return
    npc = random.choice(npcs)

    msg_action("遇见NPC", npc.name)
    console.print(f"\n  [yellow bold]{npc.name}[/yellow bold] ({npc.species}) 出现了！")
    console.print(f"  [dim]{npc.greeting}[/dim]")

    # 根据 NPC 概率配置投掷骰子决定结果
    roll = random.random()
    if roll < npc.gift_chance and npc.gifts:
        # NPC 赠送物品
        gift_data = random.choice(npc.gifts)
        item = Item(
            name=gift_data["name"], description=gift_data.get("description", ""),
            rarity=gift_data.get("rarity", "common"), effect=gift_data.get("effect", ""),
        )
        add_item(item)
        console.print(f"  [green]✦[/green] {npc.name}送了你: [{_rarity_color(item.rarity)}]{item.name}[/{_rarity_color(item.rarity)}] ({item.effect})")
        msg(f"{npc.name} 赠送了 {item.name} ({item.effect})")
        append_log(f"[NPC] {npc.name}赠送了{item.name}")
    elif roll < npc.gift_chance + npc.secret_chance and npc.secrets:
        # NPC 透露世界秘闻
        secret = random.choice(npc.secrets)
        console.print(f"  [cyan]✱[/cyan] {npc.name}低声说：\"{secret}\"")
        msg(f"{npc.name} 说：\"{secret}\"")
        append_log(f"[NPC] {npc.name}透露：{secret}")
    else:
        # Ignore（NPC 忽视玩家）
        ignore_msgs = [
            f"{npc.name}瞥了你一眼，没有搭理。",
            f"{npc.name}似乎在忙自己的事情，没注意到你。",
            f"{npc.name}摇了摇头，转身离开了。",
            f"{npc.name}嘟囔了几句听不清的话。",
        ]
        chosen_msg = random.choice(ignore_msgs)
        console.print(f"  [dim]{chosen_msg}[/dim]")
        msg(chosen_msg)
    console.print()


def _pick_from_list(options: list[tuple[str, str]], prompt_text: str,
                     console: Console) -> str | None:
    """
    展示编号列表供玩家选择，返回选中项的名称。

    支持通过序号或名称匹配进行选择。

    Args:
        options: 选项列表，每项为 (名称, 描述) 元组
        prompt_text: 输入提示文本
        console: Rich Console 实例

    Returns:
        选中的名称字符串；取消或无效输入时返回 None

    Example:
        >>> chosen = _pick_from_list([("古树之心", "幽暗森林")], "  前往> ", console)
        >>> chosen
        '古树之心'
    """
    if not options:
        return None
    console.print()
    for i, (name, desc) in enumerate(options, 1):
        console.print(f"  [cyan]{i}[/cyan]. {name}  [dim]{desc}[/dim]")
    console.print(f"  [dim]0. 取消[/dim]")
    console.print()
    try:
        choice = input(prompt_text)
    except (EOFError, KeyboardInterrupt):
        return None
    choice = choice.strip()
    # Accept number（接受数字选择）
    try:
        idx = int(choice)
        if idx == 0:
            return None
        if 1 <= idx <= len(options):
            return options[idx - 1][0]
    except ValueError:
        pass
    # Accept name directly（接受直接输入名称）
    for name, _ in options:
        if choice in name:
            return name
    return None


# ---------------------------------------------------------------------------
# Command execution
# ---------------------------------------------------------------------------

def _execute_command(cmd: str, args: str, session: GameSession,
                      narrator: Narrator, console: Console) -> bool:
    """
    执行解析后的游戏命令。

    根据命令类型分发到对应的处理逻辑，包括探索、移动、观察、对话、
    使用物品、抽卡、查看信息等。

    Args:
        cmd: 标准化命令名称（如 "explore", "go", "quit" 等）
        args: 命令参数字符串
        session: 当前游戏会话
        narrator: 叙事者实例
        console: Rich Console 实例

    Returns:
        True 表示游戏继续；False 表示退出游戏

    Example:
        >>> continue_game = _execute_command("explore", "", session, narrator, console)
        >>> continue_game
        True
    """

    if cmd == "quit":
        return False

    elif cmd == "explore":
        loc = session.location
        loc_name = loc.name if loc else "???"
        region = loc.region if loc else "???"
        msg_action("探索", loc_name)

        # Track exploration count for this location（记录该地点的探索次数）
        count = session.explore_counts.get(loc_name, 0) + 1
        session.explore_counts[loc_name] = count
        guaranteed = count <= GUARANTEED_EXPLORE_COUNT  # 前3次保证触发事件

        console.print(f"\n[dim]{session.companion_name} 开始探索 {loc_name}... (第{count}次)[/dim]")
        render_explore_animation(session.companion_name, console)
        console.print()

        # Decide if a monster encounter or event happens
        # 决定是否触发怪物遭遇或事件
        # First 3 visits: guaranteed something (40% monster, 60% event)
        # After 3: only 5% chance of anything
        roll = random.random()
        if guaranteed:
            # 保证期间的事件分配：30% 怪物、30% NPC、40% 普通事件
            monster_chance = 0.30
            npc_chance = 0.30
            event_chance = 0.40
        else:
            # 保证期结束后的低概率：2% 怪物、1% NPC、2% 事件
            monster_chance = 0.02
            npc_chance = 0.01
            event_chance = 0.02

        if roll < monster_chance:
            # Monster battle!（触发怪物战斗）
            monster = get_random_monster(region)
            if monster:
                msg_action("战斗", f"vs Lv.{monster.level} {monster.name}")
                result = run_battle(session, monster, console)
                if result.won:
                    # Apply HP loss（应用战斗中的 HP 损耗）
                    apply_stat_change("HP", -result.hp_lost)
                    # Apply rewards（应用战斗奖励）
                    if result.reward_item:
                        add_item(result.reward_item)
                        console.print(f"  [green]✦[/green] 战利品: [{_rarity_color(result.reward_item.rarity)}]{result.reward_item.name}[/{_rarity_color(result.reward_item.rarity)}] ({result.reward_item.effect})")
                    if result.reward_skill:
                        add_skill(result.reward_skill)
                        console.print(f"  [green]✦[/green] 领悟技能: [bold]{result.reward_skill.name}[/bold] (威力:{result.reward_skill.power})")
                    if result.reward_stat:
                        stat, amount = result.reward_stat
                        new_val = apply_stat_change(stat, amount)
                        console.print(f"  [green]✦[/green] 属性提升: {stat}+{amount} → {new_val}")
                    if result.reward_tickets:
                        add_tickets(result.reward_tickets)
                        console.print(f"  [yellow]✦[/yellow] 获得抽奖券 x{result.reward_tickets}")
                    append_log(f"[战斗] 击败了 Lv.{monster.level} {monster.name}！")
                    msg(f"胜利！击败了 Lv.{monster.level} {monster.name} ({result.rounds}回合, HP-{result.hp_lost})")
                else:
                    # Defeat: lose HP but don't die (floor at 1)
                    # 战败：扣减 HP 但不会死亡（下限为 1）
                    new_hp = apply_stat_change("HP", -result.hp_lost)
                    if new_hp <= 0:
                        apply_stat_change("HP", 1 - session.stats.get("HP", 0))  # set to 1
                    # Small chance to lose item or skill（小概率丢失物品或遗忘技能）
                    lost_msg = ""
                    if random.random() < 0.15 and session.inventory:
                        from .state import remove_random_item
                        lost = remove_random_item()
                        if lost:
                            lost_msg += f" 丢失了 {lost.name}..."
                    if random.random() < 0.10 and session.skills:
                        from .state import remove_random_skill
                        lost = remove_random_skill()
                        if lost:
                            lost_msg += f" 遗忘了 {lost.name}..."
                    if lost_msg:
                        console.print(f"  [red]{lost_msg.strip()}[/red]")
                    append_log(f"[战斗] 被 Lv.{monster.level} {monster.name} 击败了...{lost_msg}")
                    msg(f"战败... 被 Lv.{monster.level} {monster.name} 击倒{lost_msg}")
                console.print()

        elif roll < monster_chance + npc_chance:
            # NPC encounter at this location（触发 NPC 遭遇）
            narrative = narrator.narrate_exploration(session)[0]
            render_narration(narrative, console)
            append_log(narrative)
            _handle_npc_encounter(session, console)

        elif roll < monster_chance + npc_chance + event_chance:
            # Normal exploration with events (LLM narration)
            # 正常探索事件（LLM 叙事 + 随机事件）
            narrative, events = narrator.narrate_exploration(session)
            render_narration(narrative, console)
            append_log(narrative)
            _process_events(events, session, narrator, console)

            # If guaranteed but LLM returned no events, force a random one
            # 保证期内 LLM 未返回事件时，强制生成一个备用事件
            if guaranteed and not events:
                from .narrator import Narrator
                fallback_events = narrator._fallback_events(loc, session)
                if fallback_events:
                    _process_events(fallback_events, session, narrator, console)

        else:
            # Nothing happens (only after 3rd explore)
            # 什么都没发生（仅在保证期结束后）
            narrative = narrator.narrate_exploration(session)[0]
            render_narration(narrative, console)
            append_log(narrative)
            console.print(f"  [dim]这次探索没有特别的发现。[/dim]")

        # Award tickets: only during guaranteed explorations
        # 发放抽奖券：仅在保证期内
        if guaranteed:
            base = random.randint(EXPLORE_TICKETS_MIN, EXPLORE_TICKETS_MAX)
            lck_bonus = 1 if session.stats.get("LCK", 10) > 30 else 0
            loc_bonus = loc.ticket_bonus if loc else 0
            total_tickets = base + lck_bonus + loc_bonus
            add_tickets(total_tickets)
            console.print(f"  [yellow]✦[/yellow] 获得抽奖券 x{total_tickets}")
        else:
            console.print(f"  [dim]这片区域已经被翻遍了，不如去别处看看吧。[/dim]")
        console.print()

    elif cmd == "go":
        if not args:
            # 未指定目的地时展示可选列表
            if not session.location or not session.location.connections:
                console.print("[dim]无处可去...[/dim]")
                return True
            options = [(c, get_location(c).region if get_location(c) else "")
                       for c in session.location.connections]
            chosen = _pick_from_list(options, "  前往> ", console)
            if not chosen:
                return True
            args = chosen
        dest = get_location(args.strip())
        if not dest:
            # Fuzzy match（模糊匹配地点名）
            for name in (session.location.connections if session.location else []):
                if args.strip() in name:
                    dest = get_location(name)
                    break
        if not dest:
            console.print(f"[red]找不到地点: {args}[/red]")
            if session.location:
                console.print(f"[dim]可前往: {', '.join(session.location.connections)}[/dim]")
            return True
        if session.location and dest.name not in session.location.connections:
            console.print(f"[red]无法从 {session.location.name} 直接前往 {dest.name}[/red]")
            console.print(f"[dim]可前往: {', '.join(session.location.connections)}[/dim]")
            return True
        # Track location transition for explore count reset
        # 记录地点转换信息，用于探索计数重置逻辑
        old_name = session.location.name if session.location else None
        if old_name:
            # Start tracking the old location: record dest as a place visited since leaving
            session.locations_since_left.setdefault(old_name, set())
            # For ALL tracked locations, add dest as a new unique visit
            for tracked_loc in session.locations_since_left:
                session.locations_since_left[tracked_loc].add(dest.name)
        # Check if dest's explore count should reset (visited >=3 other places since leaving)
        # 检查目的地的探索计数是否应该重置（离开后已访问 >=3 个不同地点）
        if dest.name in session.locations_since_left:
            if len(session.locations_since_left[dest.name]) >= 3:
                session.explore_counts[dest.name] = 0
                del session.locations_since_left[dest.name]
        session.location = dest
        msg_action("前往", dest.name)
        render_travel_animation(session.companion_name, dest.name, console)
        narrative = narrator.narrate_arrival(session)
        render_narration(narrative, console)
        append_log(f"[前往 {dest.name}] {narrative}")
        # Show fixed NPCs at this location（显示目的地的固定 NPC）
        local_npcs = get_location_npcs(dest.name)
        if local_npcs:
            for npc in local_npcs:
                console.print(f"  [yellow]{npc.name}[/yellow] ({npc.species}) 在这里。")
        render_location(session, console)

    elif cmd == "look":
        msg_action("观察", session.location.name if session.location else "")
        render_look_animation(session.companion_name, console)
        render_location(session, console)

    elif cmd == "talk":
        name = session.companion_name
        msg_action("对话", name)
        render_talk_enter(name, console)
        console.print(f"[dim]  正在和 {name} 聊天... (输入 '再见' 或空行结束)[/dim]\n")
        response = random.choice(BUDDY_TALK_RESPONSES).format(name=name)
        console.print(f"  [italic]{response}[/italic]\n")
        # 对话循环，直到用户输入结束指令
        while True:
            try:
                user_input = input(f"  你> ")
            except (EOFError, KeyboardInterrupt):
                break
            user_input = user_input.strip()
            if not user_input or user_input in ("再见", "拜拜", "bye", "quit", "exit"):
                render_talk_exit(name, console)
                console.print()
                break
            response = random.choice(BUDDY_TALK_RESPONSES).format(name=name)
            console.print(f"  [italic]{response}[/italic]\n")

    elif cmd == "use":
        if not args:
            if not session.inventory:
                console.print("[dim]背包是空的。[/dim]")
                return True
            options = [(it.name, f"[{it.rarity}] {it.effect}")
                       for it in session.inventory]
            chosen = _pick_from_list(options, "  使用哪个> ", console)
            if not chosen:
                return True
            args = chosen
        # 在背包中查找匹配的物品
        item = None
        for it in session.inventory:
            if args.strip() in it.name:
                item = it
                break
        if not item:
            console.print(f"[red]背包中没有: {args}[/red]")
            return True
        msg_action("使用", item.name)
        render_use_item_animation(item.name, item.effect, console)
        _apply_item_effect(item, session, console)
        session.inventory.remove(item)
        msg(f"使用了 {item.name} ({item.effect})")

    elif cmd == "draw":
        msg_action("抽卡")
        badge, is_new, refund = draw_badge(session)
        if badge is None:
            console.print(f"[dim]抽奖券不足！需要5张，当前{session.tickets}张。[/dim]")
            return True
        render_draw_animation(badge, is_new, refund, console)
        owned, total = badge_progress(session)
        console.print(f"  [dim]徽章进度: {owned}/{total} | 剩余券: {session.tickets}[/dim]\n")

    elif cmd == "bag":
        render_inventory(session.inventory, console)

    elif cmd == "skills":
        render_skills(session.skills, console)

    elif cmd == "stats":
        render_game_stats(session, console)

    elif cmd == "badges":
        render_badges(session.badges, console)

    elif cmd == "map":
        render_map(session, console)

    elif cmd == "rest":
        msg_action("休息")
        hp_gain = random.randint(10, 20)
        apply_stat_change("HP", hp_gain)
        render_rest_animation(session.companion_name, hp_gain, console)
        msg(f"休息恢复了 HP+{hp_gain}")
        append_log(f"[休息] HP恢复{hp_gain}点")

    elif cmd == "battle":
        console.print("[yellow]对战功能正在开发中...敬请期待！[/yellow]")

    elif cmd == "help":
        console.print(HELP_TEXT)

    elif cmd == "empty":
        pass

    elif cmd == "unknown":
        console.print(f"[dim]未知命令。输入 help 查看可用命令。[/dim]")

    return True


def _apply_item_effect(item: Item, session: GameSession, console: Console) -> None:
    """
    解析并应用物品效果。

    支持格式如 "HP+20"、"ATK+3"、"全属性+2" 等效果字符串。

    Args:
        item: 要使用的物品
        session: 当前游戏会话
        console: Rich Console 实例

    Example:
        >>> _apply_item_effect(item, session, console)
    """
    import re
    # 使用正则解析效果字符串中的 属性名+/-数值 模式
    effects = re.findall(r"(\w+)([+-])(\d+)", item.effect)
    if not effects:
        console.print(f"  使用了 {item.name}！")
        return
    for stat, sign, val_str in effects:
        val = int(val_str)
        if sign == "-":
            val = -val
        if stat == "全属性":
            # 全属性效果：对所有五项属性同时生效
            for s in ("HP", "ATK", "DEF", "SPD", "LCK"):
                apply_stat_change(s, val)
            console.print(f"  使用 {item.name}：全属性 +{val_str}！")
        elif stat in session.stats:
            new_val = apply_stat_change(stat, val)
            console.print(f"  使用 {item.name}：{stat} {sign}{val_str} → {new_val}")
        else:
            console.print(f"  使用了 {item.name}！")


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def start_game(client: object, console: Console, model: str) -> None:
    """
    启动 Poke_Game（Idle Adventure）。接管终端直到退出。

    完整的游戏生命周期：
    1. 检查伙伴是否存在
    2. 获取跨终端单实例锁
    3. 注册清理回调和心跳线程
    4. 创建游戏会话并恢复存档
    5. 渲染开始画面
    6. 进入命令循环（含交互事件调度）
    7. 游戏结束时执行存档和清理

    Args:
        client: LLM 客户端对象（当前未直接使用）
        console: Rich Console 实例
        model: 模型名称（当前未直接使用）

    Example:
        >>> start_game(client, console, "gpt-5-mini")
    """

    # 1. Check companion exists（检查伙伴是否已孵化）
    try:
        from ..companion import get_companion
        companion = get_companion()
    except Exception:
        companion = None

    if not companion:
        console.print("[dim]还没有伴侣呢！先输入 /buddy 孵化一个吧。[/dim]")
        return

    # 2. Acquire lock（获取跨终端单实例锁）
    if not acquire_lock():
        console.print("[red]另一个终端正在进行 Idle Adventure！同一时间只能运行一个游戏。[/red]")
        return

    # 3. Setup cleanup（设置退出时的清理回调）
    _cleanup_done = [False]

    def _cleanup() -> None:
        """退出时的清理函数：停止心跳、结束会话、保存存档、释放锁。"""
        if _cleanup_done[0]:
            return
        _cleanup_done[0] = True
        _heartbeat_stop.set()
        s = end_session()
        if s:
            try:
                saved = roguelike_save(s)
                save_adventure_log(s)
            except Exception:
                pass
        release_lock()

    atexit.register(_cleanup)

    # 4. Start heartbeat（启动心跳线程）
    _heartbeat_stop.clear()
    hb_thread = threading.Thread(target=_heartbeat_loop, daemon=True)
    hb_thread.start()

    # 5. Create session（创建新游戏会话）
    session = new_session(
        companion_name=companion.name,
        companion_species=companion.species,
        companion_eye=companion.eye,
        companion_hat=companion.hat,
    )

    # Restore persisted loot（从存档恢复持久化数据：徽章、抽奖券、属性加成）
    restore_from_loot(session)

    # Set starting location（设置起始地点）
    start_loc = get_location(START_LOCATION)
    if start_loc:
        session.location = start_loc

    # 6. Create narrator and event scheduler（创建叙事者和事件调度器）
    narrator = Narrator(companion.name, companion.species)
    scheduler = EventScheduler()

    # 7. Render intro banner（渲染游戏开始横幅）
    render_game_banner(companion.name, companion.species, console)
    console.print()
    owned, total = badge_progress(session)
    if session.tickets > 0 or owned > 0:
        console.print(f"[dim]载入存档: {owned} 个徽章, {session.tickets} 张抽奖券[/dim]")

    # Initial arrival（初始到达叙事）
    narrative = narrator.narrate_arrival(session)
    msg(narrative)
    append_log(narrative)

    # 8. Setup prompt_toolkit session（设置 prompt_toolkit 交互会话）
    from prompt_toolkit import PromptSession

    def _get_session():
        return get_session()

    completer = GameCompleter(session_getter=_get_session)

    def _toolbar():
        return game_toolbar(_get_session)

    prompt_session = PromptSession(
        completer=completer,
        complete_while_typing=True,
        bottom_toolbar=_toolbar,
    )

    # Track current sprite state for HUD（跟踪当前精灵图状态）
    _sprite_state = [SPRITE_IDLE]

    def _redraw() -> None:
        """重绘整个游戏界面。"""
        clear_and_redraw(session, console, _sprite_state[0])

    # Initial HUD draw（初始 HUD 绘制）
    _redraw()

    # 9. Game loop（主游戏循环）
    try:
        while session.active:
            # Check for interactive event BEFORE prompt
            # 在提示输入前检查是否需要触发交互事件
            if scheduler.should_trigger():
                event = scheduler.get_event(session)
                if event:
                    _sprite_state[0] = SPRITE_HURT
                    _redraw()
                    render_event_prompt(event.prompt_text, console)
                    response = _input_with_timeout("  回复> ", 60)
                    result_text = ""
                    if response is not None and response.strip():
                        # 判断玩家回复是否为正面响应
                        if is_positive_response(event.event_id, response, event):
                            result_text = apply_positive_result(event.event_id, session, event)
                            # 方向事件特殊处理：实际执行地点移动
                            if event.event_id == "direction" and event.choices:
                                for choice in event.choices:
                                    if choice in response:
                                        dest = get_location(choice)
                                        if dest:
                                            session.location = dest
                                            arr = narrator.narrate_arrival(session)
                                            msg(arr)
                                            append_log(f"[前往 {dest.name}] {arr}")
                                        break
                        else:
                            result_text = apply_negative_result(event.event_id, session)
                    else:
                        # 超时或空回复视为负面结果
                        result_text = apply_negative_result(event.event_id, session)

                    if result_text:
                        msg(f"[事件] {result_text}")
                    append_log(f"[事件: {event.event_id}] {result_text}")

                    if not is_alive():
                        msg("[HP 降到了 0... 冒险结束]")
                        break

                    _sprite_state[0] = SPRITE_IDLE
                    _redraw()

            # Prompt（等待玩家输入命令）
            loc_name = session.location.name if session.location else "???"
            try:
                raw = prompt_session.prompt(f"[{loc_name}] {session.companion_name}> ")
            except (EOFError, KeyboardInterrupt):
                msg("[冒险中断]")
                break

            cmd, args = parse_game_command(raw)

            # Set sprite state based on command（根据命令设置精灵图状态）
            if cmd == "explore":
                _sprite_state[0] = SPRITE_EXPLORE
            elif cmd == "go":
                _sprite_state[0] = SPRITE_EXPLORE
            elif cmd == "rest":
                _sprite_state[0] = SPRITE_REST
            elif cmd == "talk":
                _sprite_state[0] = SPRITE_TALK
            elif cmd == "draw":
                _sprite_state[0] = SPRITE_IDLE

            # Info commands: redraw FIRST, then print output below
            # 信息类命令：先重绘再输出（确保信息显示在最新的 HUD 下方）
            _INFO_CMDS = ("bag", "skills", "stats", "badges", "map", "help")
            if cmd in _INFO_CMDS:
                _sprite_state[0] = SPRITE_IDLE
                _redraw()
                if not _execute_command(cmd, args, session, narrator, console):
                    break
                # Don't redraw again — leave info visible until next command
            else:
                # Action commands: execute (with animation), then redraw
                # 动作类命令：执行（含动画），然后重绘
                if not _execute_command(cmd, args, session, narrator, console):
                    break

                # Increment turn（递增回合计数，对话和无效命令不计）
                if cmd not in ("empty", "unknown", "talk"):
                    session.turn_count += 1
                    scheduler.tick()

                # Check HP（检查 HP 是否归零）
                if not is_alive():
                    _sprite_state[0] = SPRITE_HURT
                    _redraw()
                    console.print("[bold red]HP 降到了 0... 冒险结束。[/bold red]")
                    break

                # Redraw HUD after action（动作完成后重绘 HUD）
                _sprite_state[0] = SPRITE_IDLE
                if cmd != "quit":
                    _redraw()

    except Exception as e:
        console.print(f"[red]游戏出错: {e}[/red]")

    # 10. Game over（游戏结束：保存存档、渲染结算画面、释放资源）
    _heartbeat_stop.set()
    s = end_session() or session

    try:
        saved = roguelike_save(s)
        log_path = save_adventure_log(s)
        render_game_over(s, saved, str(log_path) if log_path else None, console)
    except Exception as e:
        console.print(f"[red]保存失败: {e}[/red]")

    release_lock()
    _cleanup_done[0] = True

    try:
        atexit.unregister(_cleanup)
    except Exception:
        pass

    console.print("[dim]已返回 Claude Code。[/dim]\n")
