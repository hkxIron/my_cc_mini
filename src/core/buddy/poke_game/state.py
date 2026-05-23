"""In-memory game session state — module-level singleton.

The session lives only as long as the terminal process.

本模块管理游戏会话的内存状态，使用模块级单例模式。
提供创建、获取、结束会话的接口，以及对属性、物品、技能、徽章、抽奖券等的便捷操作函数。
"""
from __future__ import annotations

from .types import GameSession, Item, Skill, Badge, INITIAL_STATS

# 模块级单例：当前游戏会话
_current_session: GameSession | None = None


def new_session(
    companion_name: str,
    companion_species: str,
    companion_eye: str,
    companion_hat: str,
) -> GameSession:
    """
    创建一个全新的游戏会话并设为当前活跃会话。

    Args:
        companion_name: 伙伴名称
        companion_species: 伙伴种族
        companion_eye: 伙伴眼睛样式
        companion_hat: 伙伴帽子样式

    Returns:
        新创建的 GameSession 实例

    Example:
        >>> session = new_session("皮卡", "电鼠", "o", "^")
        >>> session.companion_name
        '皮卡'
    """
    global _current_session
    _current_session = GameSession(
        companion_name=companion_name,
        companion_species=companion_species,
        companion_eye=companion_eye,
        companion_hat=companion_hat,
        stats=dict(INITIAL_STATS),
    )
    return _current_session


def get_session() -> GameSession | None:
    """
    获取当前活跃的游戏会话。

    Returns:
        当前 GameSession 实例，若无活跃会话则返回 None

    Example:
        >>> session = get_session()
    """
    return _current_session


def end_session() -> GameSession | None:
    """
    结束当前游戏会话，标记为非活跃并清除单例引用。

    Returns:
        结束前的 GameSession 实例（用于持久化存储），若无活跃会话则返回 None

    Example:
        >>> ended = end_session()
        >>> ended.active
        False
    """
    global _current_session
    s = _current_session
    if s:
        s.active = False
    _current_session = None
    return s


# ---------------------------------------------------------------------------
# Convenience mutators
# ---------------------------------------------------------------------------

def apply_stat_change(stat: str, amount: int) -> int:
    """
    对指定属性应用增减变化。HP 下限为 0。

    Args:
        stat: 属性名称（如 "HP", "ATK" 等）
        amount: 变化量，正数为增加，负数为减少

    Returns:
        变化后的属性新值；若无活跃会话或属性不存在则返回 0

    Example:
        >>> apply_stat_change("HP", -20)
        80
    """
    s = _current_session
    if not s or stat not in s.stats:
        return 0
    # HP 不能低于 0
    s.stats[stat] = max(0, s.stats[stat] + amount)
    return s.stats[stat]


def add_item(item: Item) -> None:
    """
    向当前会话的背包中添加一个物品。

    Args:
        item: 要添加的 Item 实例

    Example:
        >>> add_item(Item(name="草药", description="", rarity="common", effect="HP+5"))
    """
    if _current_session:
        _current_session.inventory.append(item)


def remove_random_item() -> Item | None:
    """
    从背包中随机移除并返回一个物品。

    Returns:
        被移除的 Item 实例；若背包为空或无活跃会话则返回 None

    Example:
        >>> lost_item = remove_random_item()
    """
    s = _current_session
    if not s or not s.inventory:
        return None
    import random
    item = random.choice(s.inventory)
    s.inventory.remove(item)
    return item


def add_skill(skill: Skill) -> None:
    """
    向当前会话的技能列表中添加一个技能。

    Args:
        skill: 要添加的 Skill 实例

    Example:
        >>> add_skill(Skill(name="火球术", description="", power=20, element="fire"))
    """
    if _current_session:
        _current_session.skills.append(skill)


def remove_random_skill() -> Skill | None:
    """
    从技能列表中随机移除并返回一个技能。

    Returns:
        被移除的 Skill 实例；若无技能或无活跃会话则返回 None

    Example:
        >>> lost_skill = remove_random_skill()
    """
    s = _current_session
    if not s or not s.skills:
        return None
    import random
    skill = random.choice(s.skills)
    s.skills.remove(skill)
    return skill


def add_badge(badge: Badge) -> None:
    """
    向当前会话的徽章收藏中添加一枚徽章。

    Args:
        badge: 要添加的 Badge 实例

    Example:
        >>> add_badge(Badge(badge_id="green_01", name="新芽之证", description="", tier="green", effect="HP+5"))
    """
    if _current_session:
        _current_session.badges.append(badge)


def add_tickets(amount: int) -> None:
    """
    为当前会话增加指定数量的抽奖券。

    Args:
        amount: 要增加的抽奖券数量

    Example:
        >>> add_tickets(3)
    """
    if _current_session:
        _current_session.tickets += amount


def spend_tickets(amount: int) -> bool:
    """
    尝试消费指定数量的抽奖券。

    Args:
        amount: 要消费的抽奖券数量

    Returns:
        消费成功返回 True；余额不足或无活跃会话返回 False

    Example:
        >>> spend_tickets(5)
        True
    """
    s = _current_session
    if not s or s.tickets < amount:
        return False
    s.tickets -= amount
    return True


def append_log(entry: str) -> None:
    """
    向冒险日志中追加一条记录。

    Args:
        entry: 日志条目文本

    Example:
        >>> append_log("[探索] 发现了一个宝箱")
    """
    if _current_session:
        _current_session.adventure_log.append(entry)


def is_alive() -> bool:
    """
    检查伙伴是否仍然存活（HP > 0）。

    Returns:
        存活返回 True；HP 为 0 或无活跃会话返回 False

    Example:
        >>> is_alive()
        True
    """
    s = _current_session
    return s is not None and s.stats.get("HP", 0) > 0
