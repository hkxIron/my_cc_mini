"""Idle Adventure (IA) type definitions and constants.

All game data types, RPG stats, and probability tables.
Game stats are independent of buddy's original DEBUGGING/PATIENCE/CHAOS/WISDOM/SNARK.

本模块定义了游戏中所有核心数据类型和常量，包括：
- RPG 属性体系（HP/ATK/DEF/SPD/LCK）
- Roguelike 存档概率表
- 抽奖券经济系统参数
- 徽章稀有度分层
- 元素属性和物品稀有度等级
- 各种游戏实体的数据类（Item, Skill, Badge, NPC, Monster, Location, GameSession）
"""
from __future__ import annotations

from dataclasses import dataclass, field


# ---------------------------------------------------------------------------
# Game RPG stats (independent from buddy original stats)
# ---------------------------------------------------------------------------

# 游戏中使用的五项属性名称
GAME_STAT_NAMES = ("HP", "ATK", "DEF", "SPD", "LCK")

# 每次新游戏的初始属性值
INITIAL_STATS: dict[str, int] = {
    "HP": 100,
    "ATK": 10,
    "DEF": 10,
    "SPD": 10,
    "LCK": 10,
}

MAX_STAT_BOOST = 50  # per-stat persistent boost cap（每项属性的持久加成上限）

# ---------------------------------------------------------------------------
# Roguelike save probabilities
# ---------------------------------------------------------------------------

# 游戏结束时各稀有度物品保留到存档中的概率
SAVE_PROBABILITY: dict[str, float] = {
    "common": 0.40,
    "uncommon": 0.30,
    "rare": 0.20,
    "epic": 0.10,
    "legendary": 0.05,
}

# 战斗获得的战利品保留概率乘数
BATTLE_LOOT_MULTIPLIER = 2.0

# ---------------------------------------------------------------------------
# Ticket economy
# ---------------------------------------------------------------------------

# 抽卡一次所需的抽奖券数量
TICKET_COST = 5
# 每次探索获得的抽奖券最小/最大值
EXPLORE_TICKETS_MIN = 1
EXPLORE_TICKETS_MAX = 3

# ---------------------------------------------------------------------------
# Badge tiers
# ---------------------------------------------------------------------------

# 徽章等级（从低到高）
BADGE_TIERS = ("green", "purple", "red", "gold")

# 各等级徽章的抽取概率
DRAW_PROBABILITY: dict[str, float] = {
    "green": 0.60,
    "purple": 0.25,
    "red": 0.10,
    "gold": 0.05,
}

# 抽到重复徽章时退还的抽奖券数量
DUPLICATE_REFUND: dict[str, int] = {
    "green": 3,
    "purple": 8,
    "red": 20,
    "gold": 50,
}

# 各等级徽章对应的终端显示颜色
BADGE_COLORS: dict[str, str] = {
    "green": "green",
    "purple": "magenta",
    "red": "red",
    "gold": "yellow",
}

# ---------------------------------------------------------------------------
# Elements
# ---------------------------------------------------------------------------

# 游戏中的六种元素类型
ELEMENTS = ("fire", "water", "earth", "wind", "shadow", "light")

# ---------------------------------------------------------------------------
# Item rarities (shared with buddy system)
# ---------------------------------------------------------------------------

# 物品稀有度等级（从低到高）
RARITIES = ("common", "uncommon", "rare", "epic", "legendary")

# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass
class Item:
    """
    游戏中的道具/物品数据类。

    Args:
        name: 物品名称
        description: 物品描述文本
        rarity: 稀有度（common/uncommon/rare/epic/legendary）
        effect: 效果描述，如 "HP+20", "ATK+3"
        from_battle: 是否为战斗获得的战利品（影响存档保留概率）

    Example:
        >>> item = Item(name="生命草", description="恢复少量HP", rarity="common", effect="HP+10")
        >>> item.rarity
        'common'
    """
    name: str
    description: str
    rarity: str  # common/uncommon/rare/epic/legendary
    effect: str  # e.g. "HP+20", "ATK+3"
    from_battle: bool = False


@dataclass
class Skill:
    """
    游戏中的技能数据类。

    Args:
        name: 技能名称
        description: 技能描述文本
        power: 技能威力值（1-100）
        element: 元素属性（fire/water/earth/wind/shadow/light）
        from_battle: 是否为战斗中领悟的技能

    Example:
        >>> skill = Skill(name="火球术", description="发射火球", power=20, element="fire")
        >>> skill.power
        20
    """
    name: str
    description: str
    power: int  # 1-100
    element: str  # fire/water/earth/wind/shadow/light
    from_battle: bool = False


@dataclass
class Badge:
    """
    游戏中的徽章数据类。全游戏共 32 枚可收集徽章。

    Args:
        badge_id: 徽章唯一标识符，格式如 "green_01", "gold_02"
        name: 徽章显示名称
        description: 徽章描述文本
        tier: 徽章等级（green/purple/red/gold）
        effect: 被动效果描述

    Example:
        >>> badge = Badge(badge_id="green_01", name="新芽之证", description="初次探索的纪念", tier="green", effect="HP+5")
        >>> badge.tier
        'green'
    """
    badge_id: str  # "green_01" .. "gold_02"
    name: str
    description: str
    tier: str  # green/purple/red/gold
    effect: str  # passive effect description


@dataclass
class NPC:
    """
    游戏中的 NPC（非玩家角色）数据类。

    Args:
        name: NPC 名称
        species: NPC 种族
        personality: 性格描述
        disposition: 对玩家的态度（friendly/neutral/hostile）
        greeting: 见面时的问候语
        gifts: 可能赠送的物品列表
        secrets: 可能透露的世界秘闻列表
        gift_chance: 赠送物品的概率
        ignore_chance: 忽视玩家的概率
        secret_chance: 透露秘密的概率

    Example:
        >>> npc = NPC(name="老树精", species="树精", personality="慈祥", disposition="friendly")
        >>> npc.disposition
        'friendly'
    """
    name: str
    species: str
    personality: str
    disposition: str  # friendly/neutral/hostile
    greeting: str = ""  # what they say when you meet them
    gifts: list[dict] = field(default_factory=list)  # possible items to give
    secrets: list[str] = field(default_factory=list)  # world lore snippets
    # Probabilities for encounter outcomes
    gift_chance: float = 0.30  # chance to give an item
    ignore_chance: float = 0.30  # chance to ignore you
    secret_chance: float = 0.40  # chance to tell a secret


@dataclass
class Monster:
    """
    游戏中的怪物数据类。

    Args:
        name: 怪物名称
        species: 怪物种族
        hp: 生命值
        atk: 攻击力
        defense: 防御力（注意：不能用 'def'，Python 保留字）
        spd: 速度
        element: 元素属性（fire/water/earth/wind/shadow/light）
        level: 等级（1-10），影响掉落奖励
        description: 怪物描述文本

    Example:
        >>> monster = Monster(name="暗影狼", species="野兽", hp=30, atk=8, defense=4, spd=7, element="shadow", level=2)
        >>> monster.level
        2
    """
    name: str
    species: str
    hp: int
    atk: int
    defense: int  # 'def' is reserved
    spd: int
    element: str  # fire/water/earth/wind/shadow/light
    level: int  # 1-10, affects rewards
    description: str = ""


@dataclass
class Location:
    """
    游戏中的地点数据类。

    Args:
        name: 地点名称
        region: 所属区域名称
        description: 地点描述文本
        connections: 可直接前往的相连地点名称列表
        event_weights: 各类事件发生的权重字典
        ticket_bonus: 该地点额外奖励的抽奖券数（0-2）

    Example:
        >>> loc = Location(name="林间小径", region="幽暗森林", description="阳光透过树冠...", connections=["古树之心"])
        >>> loc.region
        '幽暗森林'
    """
    name: str
    region: str
    description: str
    connections: list[str] = field(default_factory=list)
    event_weights: dict[str, float] = field(default_factory=dict)
    ticket_bonus: int = 0  # extra tickets from this location (0-2)


@dataclass
class GameSession:
    """
    游戏会话数据类，保存一次完整游戏运行的所有状态。

    Args:
        companion_name: 伙伴名称
        companion_species: 伙伴种族
        companion_eye: 伙伴眼睛样式字符
        companion_hat: 伙伴帽子样式字符
        stats: RPG 属性字典
        location: 当前所在地点
        inventory: 背包物品列表
        skills: 已学技能列表
        badges: 已收集徽章列表
        tickets: 当前持有抽奖券数
        adventure_log: 冒险日志条目列表
        summary_history: 历史摘要文本
        turn_count: 当前回合数
        mood: 伙伴心情值（0-100）
        active: 游戏是否仍在进行中
        explore_counts: 各地点已探索次数（用于保证前3次必出事件）
        locations_since_left: 离开某地点后访问过的其他地点集合（用于重置探索计数）

    Example:
        >>> session = GameSession(companion_name="皮卡", companion_species="电鼠", companion_eye="o", companion_hat="^")
        >>> session.stats["HP"]
        100
    """
    # Buddy identity (appearance only, no original stats)
    companion_name: str
    companion_species: str
    companion_eye: str
    companion_hat: str
    # Game RPG stats
    stats: dict[str, int] = field(default_factory=lambda: dict(INITIAL_STATS))
    # Current state
    location: Location | None = None
    inventory: list[Item] = field(default_factory=list)
    skills: list[Skill] = field(default_factory=list)
    badges: list[Badge] = field(default_factory=list)
    tickets: int = 0
    # Log & history
    adventure_log: list[str] = field(default_factory=list)
    summary_history: str = ""
    # Counters
    turn_count: int = 0
    mood: int = 80  # 0-100
    # Flags
    active: bool = True
    # Exploration counts per location (for guaranteed-event first 3 visits)
    explore_counts: dict[str, int] = field(default_factory=dict)
    # Tracks unique locations visited since leaving each location
    # Used to determine when explore_counts should reset (need >=3 other locations)
    locations_since_left: dict[str, set] = field(default_factory=dict)

# 每个地点前N次探索保证触发事件的次数
# Number of guaranteed-event explorations per location
GUARANTEED_EXPLORE_COUNT = 3
# 保证次数用完后，事件触发的低概率
# Event probability after guaranteed explorations are used up
POST_GUARANTEE_EVENT_CHANCE = 0.05
