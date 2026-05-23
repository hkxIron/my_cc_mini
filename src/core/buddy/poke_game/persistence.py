"""Roguelike persistence — save/load loot between runs.

Storage: ~/.config/mini-claude/companion_loot.json
Adventure logs: ~/.config/mini-claude/adventure_logs/{timestamp}.txt

Badges are 100% kept. Items/skills use probability-based retention.

本模块实现 Roguelike 风格的存档系统，管理跨游戏运行的数据持久化：
- 徽章：100% 保留
- 物品/技能：基于稀有度概率保留（战斗获得的概率翻倍）
- 抽奖券：保留 50%
- 属性加成：保留增长的 1/3（有上限）
- 冒险日志：按时间戳保存为文本文件
"""
from __future__ import annotations

import json
import random
import time
from pathlib import Path

from .types import (
    Badge,
    GameSession,
    Item,
    Skill,
    SAVE_PROBABILITY,
    BATTLE_LOOT_MULTIPLIER,
    MAX_STAT_BOOST,
)
from .badges import ALL_BADGES

# 配置目录和文件路径
_CONFIG_DIR = Path.home() / ".config" / "mini-claude"
_LOOT_FILE = _CONFIG_DIR / "companion_loot.json"
_LOG_DIR = _CONFIG_DIR / "adventure_logs"


def load_loot() -> dict:
    """
    从磁盘加载持久化的战利品数据。

    若文件不存在或损坏，返回初始化的空数据字典。

    Returns:
        包含 items, skills, stat_boosts, badges, tickets_banked, total_runs, battle_wins 的字典

    Example:
        >>> loot = load_loot()
        >>> loot["badges"]
        ['green_01', 'purple_03']
    """
    if not _LOOT_FILE.exists():
        return {
            "items": [],
            "skills": [],
            "stat_boosts": {},
            "badges": [],
            "tickets_banked": 0,
            "total_runs": 0,
            "battle_wins": 0,
        }
    try:
        data = json.loads(_LOOT_FILE.read_text(encoding="utf-8"))
        # Ensure all keys exist（确保所有必需的键都存在）
        data.setdefault("items", [])
        data.setdefault("skills", [])
        data.setdefault("stat_boosts", {})
        data.setdefault("badges", [])
        data.setdefault("tickets_banked", 0)
        data.setdefault("total_runs", 0)
        data.setdefault("battle_wins", 0)
        return data
    except (json.JSONDecodeError, TypeError):
        # 文件损坏时返回空数据
        return {
            "items": [], "skills": [], "stat_boosts": {},
            "badges": [], "tickets_banked": 0, "total_runs": 0, "battle_wins": 0,
        }


def save_loot(loot: dict) -> None:
    """
    将战利品数据保存到磁盘。

    自动创建配置目录（如不存在）。

    Args:
        loot: 要保存的战利品字典

    Example:
        >>> save_loot({"badges": ["green_01"], "tickets_banked": 10, ...})
    """
    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    _LOOT_FILE.write_text(json.dumps(loot, indent=2, ensure_ascii=False), encoding="utf-8")


def roguelike_save(session: GameSession) -> dict:
    """
    游戏结束时执行 Roguelike 风格存档。

    存档规则：
    - 物品：按稀有度概率保留（战斗物品概率翻倍）
    - 技能：按威力推算稀有度后概率保留（战斗技能概率翻倍）
    - 徽章：100% 保留
    - 抽奖券：保留 50%
    - 属性加成：保留增长的 1/3（累计有上限 MAX_STAT_BOOST）

    Args:
        session: 结束时的游戏会话

    Returns:
        记录实际保留内容的字典（用于结算画面显示），包含：
        items, skills, stat_changes, badges, tickets

    Example:
        >>> saved = roguelike_save(session)
        >>> len(saved["badges"])
        3
    """
    loot = load_loot()
    saved = {"items": [], "skills": [], "stat_changes": {}, "badges": [], "tickets": 0}

    # Items — probability based（物品按稀有度概率保留）
    for item in session.inventory:
        prob = SAVE_PROBABILITY.get(item.rarity, 0.20)
        if item.from_battle:
            # 战斗获得的物品保留概率翻倍
            prob = min(prob * BATTLE_LOOT_MULTIPLIER, 1.0)
        if random.random() < prob:
            loot["items"].append({
                "name": item.name, "rarity": item.rarity,
                "effect": item.effect, "from_battle": item.from_battle,
                "description": item.description,
            })
            saved["items"].append(item)

    # Skills — probability based（技能按威力推算稀有度后概率保留）
    for skill in session.skills:
        # Skill rarity approximated from power（根据威力推算稀有度）
        if skill.power >= 80:
            rarity = "legendary"
        elif skill.power >= 60:
            rarity = "epic"
        elif skill.power >= 40:
            rarity = "rare"
        elif skill.power >= 20:
            rarity = "uncommon"
        else:
            rarity = "common"
        prob = SAVE_PROBABILITY.get(rarity, 0.20)
        if skill.from_battle:
            prob = min(prob * BATTLE_LOOT_MULTIPLIER, 1.0)
        if random.random() < prob:
            loot["skills"].append({
                "name": skill.name, "power": skill.power,
                "element": skill.element, "from_battle": skill.from_battle,
                "description": skill.description,
            })
            saved["skills"].append(skill)

    # Badges — 100% kept（徽章 100% 保留）
    existing_badges = set(loot["badges"])
    for badge in session.badges:
        if badge.badge_id not in existing_badges:
            loot["badges"].append(badge.badge_id)
            saved["badges"].append(badge)
            existing_badges.add(badge.badge_id)

    # Tickets — keep 50%（抽奖券保留 50%）
    banked = session.tickets // 2
    loot["tickets_banked"] = loot.get("tickets_banked", 0) + banked
    saved["tickets"] = banked

    # Stat boosts — not persisted to loot (game-session only)
    # But we track cumulative stat boosts with a cap
    # 属性加成：保留增长的 1/3，但有累计上限
    existing_boosts = loot.get("stat_boosts", {})
    for stat, val in session.stats.items():
        from .types import INITIAL_STATS
        gain = val - INITIAL_STATS.get(stat, 0)
        if gain > 0:
            # Save a fraction of gains（保留增长的 1/3）
            keep = max(1, gain // 3)
            old = existing_boosts.get(stat, 0)
            # 确保不超过每项属性的加成上限
            new_val = min(old + keep, MAX_STAT_BOOST)
            if new_val > old:
                existing_boosts[stat] = new_val
                saved["stat_changes"][stat] = new_val - old
    loot["stat_boosts"] = existing_boosts

    # Run counter（递增总运行次数）
    loot["total_runs"] = loot.get("total_runs", 0) + 1

    save_loot(loot)
    return saved


def restore_from_loot(session: GameSession) -> None:
    """
    从持久化存档恢复数据到新游戏会话中。

    恢复内容包括：已收集的徽章、存入的抽奖券、累积的属性加成。

    Args:
        session: 新创建的游戏会话

    Example:
        >>> restore_from_loot(session)
        >>> len(session.badges)  # 恢复了之前收集的徽章
        5
    """
    loot = load_loot()

    # Restore badges（恢复已收集的徽章）
    for badge_id in loot.get("badges", []):
        badge = ALL_BADGES.get(badge_id)
        if badge and badge_id not in {b.badge_id for b in session.badges}:
            session.badges.append(badge)

    # Restore banked tickets（恢复存入的抽奖券）
    session.tickets += loot.get("tickets_banked", 0)

    # Apply persistent stat boosts（应用累积的属性加成）
    for stat, amount in loot.get("stat_boosts", {}).items():
        if stat in session.stats:
            session.stats[stat] += amount


def save_adventure_log(session: GameSession) -> Path | None:
    """
    将冒险日志保存为带时间戳的文本文件。

    文件保存在 ~/.config/mini-claude/adventure_logs/ 目录下。

    Args:
        session: 游戏会话

    Returns:
        保存的文件路径；若日志为空则返回 None

    Example:
        >>> path = save_adventure_log(session)
        >>> str(path)
        '/home/user/.config/mini-claude/adventure_logs/20260523_143000.txt'
    """
    if not session.adventure_log:
        return None
    _LOG_DIR.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    path = _LOG_DIR / f"{ts}.txt"
    content = f"# {session.companion_name} 的冒险日志\n"
    content += f"# {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n"
    content += "\n\n".join(session.adventure_log)
    path.write_text(content, encoding="utf-8")
    return path
