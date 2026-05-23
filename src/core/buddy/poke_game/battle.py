"""Auto-battle system — Pokemon-style turn-based automatic combat.

Battles are fully automatic. Each turn both sides attack, with stats
determining damage, speed determining who goes first.

本模块实现了类宝可梦风格的自动回合制战斗系统：
- 元素克制关系（简化版石头剪刀布）
- 伤害公式计算（含暴击机制）
- 战斗奖励生成（物品、技能、属性、抽奖券）
- 完整的战斗流程引擎（自动执行直到一方倒下或达到回合上限）
"""
from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass, field

from rich.console import Console
from rich.panel import Panel
from rich.text import Text
from rich import box

from .types import GameSession, Monster, Item, Skill, ELEMENTS


# ---------------------------------------------------------------------------
# Element effectiveness (simplified rock-paper-scissors)
# ---------------------------------------------------------------------------

# element → list of elements it's strong against
# 元素克制表：键元素 克制 值列表中的元素
ELEMENT_ADVANTAGE: dict[str, list[str]] = {
    "fire":   ["earth", "wind"],
    "water":  ["fire", "shadow"],
    "earth":  ["wind", "light"],
    "wind":   ["water", "earth"],
    "shadow": ["light", "earth"],
    "light":  ["shadow", "fire"],
}


def _element_multiplier(attacker_elem: str, defender_elem: str) -> float:
    """
    根据攻守双方的元素属性计算伤害倍率。

    Args:
        attacker_elem: 攻击方元素属性
        defender_elem: 防御方元素属性

    Returns:
        伤害倍率：克制时 1.3，被克制时 0.7，其他情况 1.0

    Example:
        >>> _element_multiplier("fire", "earth")
        1.3
        >>> _element_multiplier("fire", "water")
        0.7
        >>> _element_multiplier("fire", "shadow")
        1.0
    """
    advantages = ELEMENT_ADVANTAGE.get(attacker_elem, [])
    if defender_elem in advantages:
        return 1.3
    # Check if defender has advantage (means we're weak)
    # 检查防御方是否克制攻击方
    defender_advantages = ELEMENT_ADVANTAGE.get(defender_elem, [])
    if attacker_elem in defender_advantages:
        return 0.7
    return 1.0


# ---------------------------------------------------------------------------
# Damage formula
# ---------------------------------------------------------------------------

def _calc_damage(atk: int, defense: int, skill_power: int = 0,
                  elem_mult: float = 1.0) -> int:
    """
    计算单次攻击造成的伤害值。

    公式：base = max(1, ATK - DEF/2) + skill_power/5
    最终伤害 = base * elem_mult * random(0.85, 1.15)，最小为 1。

    Args:
        atk: 攻击方攻击力
        defense: 防御方防御力
        skill_power: 技能威力加成（0 表示普通攻击）
        elem_mult: 元素克制倍率

    Returns:
        计算后的伤害值（最小为 1）

    Example:
        >>> _calc_damage(20, 10, skill_power=30, elem_mult=1.3)
        25  # 实际值因随机波动而异
    """
    base = max(1, atk - defense // 2)
    if skill_power > 0:
        base = base + skill_power // 5
    # 应用元素倍率和随机波动
    damage = int(base * elem_mult * random.uniform(0.85, 1.15))
    return max(1, damage)


# ---------------------------------------------------------------------------
# Battle result
# ---------------------------------------------------------------------------

@dataclass
class BattleResult:
    """
    战斗结果数据类，记录一场战斗的完整结果。

    Args:
        won: 玩家是否胜利
        rounds: 战斗持续的回合数
        hp_lost: 玩家损失的 HP 总量
        log: 战斗日志文本列表
        reward_item: 奖励物品（仅胜利时）
        reward_skill: 奖励技能（仅胜利时）
        reward_stat: 属性提升元组 (属性名, 数值)（仅胜利时）
        reward_tickets: 奖励抽奖券数量

    Example:
        >>> result = BattleResult(won=True, rounds=5, hp_lost=30)
        >>> result.won
        True
    """
    won: bool
    rounds: int
    hp_lost: int  # how much HP the player lost
    log: list[str] = field(default_factory=list)
    # Rewards (only if won)
    reward_item: Item | None = None
    reward_skill: Skill | None = None
    reward_stat: tuple[str, int] | None = None  # (stat_name, amount)
    reward_tickets: int = 0


# ---------------------------------------------------------------------------
# Reward pools
# ---------------------------------------------------------------------------

# 战斗可掉落的物品池
_BATTLE_ITEMS: list[dict] = [
    {"name": "怪物精华", "rarity": "common", "effect": "ATK+1", "description": "击败怪物后提取的精华"},
    {"name": "野兽之牙", "rarity": "common", "effect": "ATK+2", "description": "锋利的獠牙"},
    {"name": "坚韧外壳", "rarity": "uncommon", "effect": "DEF+2", "description": "坚硬的甲壳碎片"},
    {"name": "元素结晶", "rarity": "uncommon", "effect": "LCK+2", "description": "凝聚的元素之力"},
    {"name": "战斗回忆", "rarity": "rare", "effect": "ATK+4", "description": "战斗中领悟的力量"},
    {"name": "守护之心", "rarity": "rare", "effect": "DEF+4", "description": "守护同伴的决心结晶"},
    {"name": "生命之泉", "rarity": "epic", "effect": "HP+30", "description": "蕴含强大生命力的泉水"},
]

# 战斗可领悟的技能池
_BATTLE_SKILLS: list[dict] = [
    {"name": "猛击", "power": 20, "element": "earth", "description": "全力一击"},
    {"name": "疾风突刺", "power": 25, "element": "wind", "description": "极速突进攻击"},
    {"name": "火焰吐息", "power": 30, "element": "fire", "description": "喷射灼热火焰"},
    {"name": "暗影利爪", "power": 30, "element": "shadow", "description": "暗影化的锐利爪击"},
    {"name": "圣光冲击", "power": 35, "element": "light", "description": "凝聚圣光的冲击波"},
    {"name": "海啸之力", "power": 35, "element": "water", "description": "召唤海啸的力量"},
]


def _generate_rewards(monster: Monster, session: GameSession) -> BattleResult:
    """
    根据怪物等级生成战斗奖励。

    奖励包括抽奖券、物品（概率与等级挂钩）、技能（概率与等级挂钩）和属性提升。

    Args:
        monster: 被击败的怪物实例
        session: 当前游戏会话

    Returns:
        包含所有奖励信息的 BattleResult（won=True, rounds/hp_lost 需要后续填充）

    Example:
        >>> result = _generate_rewards(monster, session)
        >>> result.reward_tickets
        2
    """
    result = BattleResult(won=True, rounds=0, hp_lost=0)

    # Tickets: level-based（抽奖券数量基于怪物等级）
    result.reward_tickets = random.randint(1, max(1, monster.level // 2))

    # Item chance: 40% + 5% per level（物品掉落概率随等级提升）
    if random.random() < 0.40 + monster.level * 0.05:
        # Higher level = better items（高等级怪物掉落更好的物品）
        if monster.level >= 7:
            pool = [i for i in _BATTLE_ITEMS if i["rarity"] in ("rare", "epic")]
        elif monster.level >= 4:
            pool = [i for i in _BATTLE_ITEMS if i["rarity"] in ("uncommon", "rare")]
        else:
            pool = [i for i in _BATTLE_ITEMS if i["rarity"] in ("common", "uncommon")]
        if pool:
            data = random.choice(pool)
            result.reward_item = Item(
                name=data["name"], description=data["description"],
                rarity=data["rarity"], effect=data["effect"], from_battle=True,
            )

    # Skill chance: 15% + 3% per level（技能领悟概率随等级提升）
    if random.random() < 0.15 + monster.level * 0.03:
        # 只选择威力不超过 怪物等级*8 的技能
        pool = [s for s in _BATTLE_SKILLS if s["power"] <= monster.level * 8]
        if pool:
            data = random.choice(pool)
            result.reward_skill = Skill(
                name=data["name"], description=data["description"],
                power=data["power"], element=data["element"], from_battle=True,
            )

    # Stat boost: 30% chance（30% 概率获得属性提升）
    if random.random() < 0.30:
        stat = random.choice(["ATK", "DEF", "SPD", "LCK"])
        amount = random.randint(1, max(1, monster.level // 3))
        result.reward_stat = (stat, amount)

    return result


# ---------------------------------------------------------------------------
# Auto-battle engine
# ---------------------------------------------------------------------------

def run_battle(session: GameSession, monster: Monster,
                console: Console) -> BattleResult:
    """
    运行一场完整的自动回合制战斗。

    战斗流程：
    1. 根据 SPD 决定先手顺序
    2. 每回合双方各攻击一次（先手方先攻击）
    3. 一方 HP 归零或达到 20 回合上限时结束
    4. 胜利时生成奖励

    Args:
        session: 当前游戏会话
        monster: 对战的怪物实例
        console: Rich Console 用于输出战斗画面

    Returns:
        BattleResult 包含胜负、回合数、HP损失和奖励

    Example:
        >>> result = run_battle(session, monster, console)
        >>> if result.won:
        ...     print(f"胜利！耗时{result.rounds}回合")
    """
    name = session.companion_name
    player_hp = session.stats.get("HP", 1)
    player_atk = session.stats.get("ATK", 10)
    player_def = session.stats.get("DEF", 10)
    player_spd = session.stats.get("SPD", 10)

    monster_hp = monster.hp
    monster_max_hp = monster.hp

    # Determine player element from best skill, or "light" default
    # 根据最强技能确定玩家元素属性，默认为 light
    player_elem = "light"
    if session.skills:
        best_skill = max(session.skills, key=lambda s: s.power)
        player_elem = best_skill.element

    # 计算双方的元素克制倍率
    elem_mult_player = _element_multiplier(player_elem, monster.element)
    elem_mult_monster = _element_multiplier(monster.element, player_elem)

    # Skill power bonus (best skill)
    # 最强技能的威力加成
    skill_power = max((s.power for s in session.skills), default=0)

    log: list[str] = []
    round_num = 0
    start_hp = player_hp

    # Battle header（战斗开始界面）
    console.print()
    console.print(Panel(
        f"[bold red]野生的 {monster.name} 出现了！[/bold red]\n"
        f"[dim]{monster.description}[/dim]\n\n"
        f"  Lv.{monster.level} {monster.species} [{monster.element}]\n"
        f"  HP:{monster.hp}  ATK:{monster.atk}  DEF:{monster.defense}  SPD:{monster.spd}",
        title="[bold]战斗开始[/bold]",
        border_style="red",
        box=box.HEAVY,
    ))

    time.sleep(0.8)

    # 主战斗循环：双方 HP > 0 且未超过 20 回合
    while player_hp > 0 and monster_hp > 0 and round_num < 20:
        round_num += 1

        # Determine turn order by speed（根据速度决定先后手）
        player_first = player_spd >= monster.spd
        if player_spd == monster.spd:
            # 速度相同时随机决定
            player_first = random.random() < 0.5

        def _player_attack() -> str:
            """玩家攻击逻辑，含暴击判定。"""
            nonlocal monster_hp
            dmg = _calc_damage(player_atk, monster.defense, skill_power, elem_mult_player)
            # Critical hit (LCK based)（基于 LCK 的暴击判定）
            crit = ""
            lck = session.stats.get("LCK", 10)
            if random.random() < lck / 200:  # max 50% crit at LCK=100
                dmg = int(dmg * 1.5)
                crit = " [yellow]暴击！[/yellow]"
            monster_hp = max(0, monster_hp - dmg)
            return f"  {name} 发起攻击！造成 [bold]{dmg}[/bold] 点伤害！{crit} (怪物HP: {monster_hp}/{monster_max_hp})"

        def _monster_attack() -> str:
            """怪物攻击逻辑。"""
            nonlocal player_hp
            dmg = _calc_damage(monster.atk, player_def, 0, elem_mult_monster)
            player_hp = max(0, player_hp - dmg)
            return f"  {monster.name} 反击！造成 [bold]{dmg}[/bold] 点伤害！ (你的HP: {player_hp})"

        console.print(f"\n[dim]— 第 {round_num} 回合 —[/dim]")
        time.sleep(0.3)

        # 根据先后手顺序执行攻击
        if player_first:
            msg = _player_attack()
            console.print(msg)
            log.append(msg)
            time.sleep(0.3)
            if monster_hp > 0:
                msg = _monster_attack()
                console.print(msg)
                log.append(msg)
                time.sleep(0.3)
        else:
            msg = _monster_attack()
            console.print(msg)
            log.append(msg)
            time.sleep(0.3)
            if player_hp > 0:
                msg = _player_attack()
                console.print(msg)
                log.append(msg)
                time.sleep(0.3)

    # Battle result（战斗结算）
    hp_lost = start_hp - player_hp
    console.print()

    if monster_hp <= 0:
        # Victory（胜利）
        console.print(Panel(
            f"[bold green]胜利！[/bold green] {name} 击败了 {monster.name}！\n"
            f"  耗时 {round_num} 回合，损失 {hp_lost} HP",
            border_style="green",
        ))

        result = _generate_rewards(monster, session)
        result.rounds = round_num
        result.hp_lost = hp_lost
        result.log = log
        return result

    else:
        # Defeat（战败）
        console.print(Panel(
            f"[bold red]战败...[/bold red] {name} 被 {monster.name} 击倒了。\n"
            f"  坚持了 {round_num} 回合",
            border_style="red",
        ))
        return BattleResult(
            won=False, rounds=round_num, hp_lost=hp_lost, log=log,
        )
