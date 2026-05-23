"""Buddy 类型定义与常量模块。

本模块定义了伙伴系统（Buddy System）的核心数据类型和常量，包括：
- 稀有度（Rarity）等级及其权重、星级、颜色映射
- 物种（Species）列表
- 外观元素（眼睛、帽子）
- 属性名称
- 各种数据类（CompanionBones, CompanionSoul, StoredCompanion, Companion）

Port of claude-code-main/src/buddy/types.ts
"""
from __future__ import annotations

from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Rarities（稀有度定义）
# ---------------------------------------------------------------------------

# 所有稀有度等级，从低到高排列
RARITIES = ('common', 'uncommon', 'rare', 'epic', 'legendary')

# 稀有度权重：用于加权随机抽取，数值越大出现概率越高
RARITY_WEIGHTS: dict[str, int] = {
    'common': 60,
    'uncommon': 25,
    'rare': 10,
    'epic': 4,
    'legendary': 1,
}

# 稀有度对应的星级显示符号
RARITY_STARS: dict[str, str] = {
    'common': '★',
    'uncommon': '★★',
    'rare': '★★★',
    'epic': '★★★★',
    'legendary': '★★★★★',
}

# Mapped to rich style names (original uses theme keys)
# 稀有度对应的 rich 库样式颜色名
RARITY_COLORS: dict[str, str] = {
    'common': 'dim',
    'uncommon': 'green',
    'rare': 'blue',
    'epic': 'magenta',
    'legendary': 'yellow',
}

# 稀有度对应的属性下限值：稀有度越高，属性基础值越高
RARITY_FLOOR: dict[str, int] = {
    'common': 5,
    'uncommon': 15,
    'rare': 25,
    'epic': 35,
    'legendary': 50,
}

# ---------------------------------------------------------------------------
# Species（物种定义）
# ---------------------------------------------------------------------------

# 标准物种池：随机孵化时从此池中抽取
SPECIES = (
    'duck', 'goose', 'blob', 'cat', 'dragon', 'octopus', 'owl', 'penguin',
    'turtle', 'snail', 'ghost', 'axolotl', 'capybara', 'cactus', 'robot',
    'rabbit', 'mushroom', 'chonk',
)

# Bonus species — only available via CC_MINI_BUDDY_SEED, not in random pool
# 彩蛋物种：仅通过环境变量 CC_MINI_BUDDY_SEED 触发，不在随机池中
BONUS_SPECIES = ('pikachu',)
# 完整物种列表（标准 + 彩蛋）
ALL_SPECIES = SPECIES + BONUS_SPECIES

# ---------------------------------------------------------------------------
# Appearance（外观元素）
# ---------------------------------------------------------------------------

# 可选的眼睛字符样式
EYES = ('·', '✦', '×', '◉', '@', '°')
# ·  ✦  ×  ◉  @  °

# 可选的帽子类型
HATS = ('none', 'crown', 'tophat', 'propeller', 'halo', 'wizard', 'beanie', 'tinyduck')

# ---------------------------------------------------------------------------
# Stats（属性名称）
# ---------------------------------------------------------------------------

# 伙伴五维属性名：调试力、耐心、混沌、智慧、毒舌
STAT_NAMES = ('DEBUGGING', 'PATIENCE', 'CHAOS', 'WISDOM', 'SNARK')

# ---------------------------------------------------------------------------
# Dataclasses（数据类定义）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CompanionBones:
    """伙伴的确定性骨架部分——由 hash(userId) 推导生成。

    骨架信息不持久化存储，每次需要时从用户 ID 重新生成，
    确保用户无法通过修改存储文件来篡改稀有度等属性。

    Attributes:
        rarity: 稀有度等级
        species: 物种类型
        eye: 眼睛字符
        hat: 帽子类型
        shiny: 是否为闪光（极稀有变体）
        stats: 五维属性值字典

    Example:
        >>> bones = CompanionBones(rarity='rare', species='cat', eye='·', hat='crown', shiny=False, stats={'DEBUGGING': 50})
    """
    rarity: str
    species: str
    eye: str
    hat: str
    shiny: bool
    stats: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class CompanionSoul:
    """伙伴的灵魂部分——由 LLM 模型生成，首次孵化后存储到配置文件中。

    Attributes:
        name: 伙伴名字（1-2 个单词）
        personality: 性格描述（一句话，80 字符以内）

    Example:
        >>> soul = CompanionSoul(name='Pixel', personality='A mischievous cat who debugs by napping on keyboards.')
    """
    name: str
    personality: str


@dataclass(frozen=True)
class StoredCompanion:
    """持久化存储到磁盘的伙伴数据。

    Attributes:
        name: 伙伴名字
        personality: 性格描述
        hatched_at: 孵化时间戳（毫秒级 Unix 时间）

    Example:
        >>> stored = StoredCompanion(name='Buddy', personality='A quiet duck.', hatched_at=1700000000000)
    """
    name: str
    personality: str
    hatched_at: int  # ms since epoch


@dataclass(frozen=True)
class StoredCompanionWithSeed(StoredCompanion):
    """带有生成种子的存储伙伴数据，用于多伙伴场景下重建骨架。

    Attributes:
        seed: 用于生成骨架的种子字符串，为空时退回到默认种子

    Example:
        >>> sc = StoredCompanionWithSeed(name='Buddy', personality='A quiet duck.', hatched_at=1700000000000, seed='buddy-new-abc123')
    """
    seed: str = ''


@dataclass(frozen=True)
class Companion:
    """完整的伙伴实例 = 骨架（Bones） + 灵魂（Soul） + 元数据。

    该数据类是运行时使用的完整伙伴表示，组合了从 ID 推导的骨架属性
    与从磁盘加载的灵魂信息。

    Attributes:
        rarity: 稀有度等级
        species: 物种类型
        eye: 眼睛字符
        hat: 帽子类型
        shiny: 是否为闪光变体
        stats: 五维属性值字典
        name: 伙伴名字
        personality: 性格描述
        hatched_at: 孵化时间戳（毫秒级 Unix 时间）

    Example:
        >>> comp = Companion(rarity='epic', species='dragon', eye='◉', hat='wizard',
        ...                  shiny=True, stats={'DEBUGGING': 80}, name='Ember', personality='Fiery.', hatched_at=1700000000000)
    """
    # Bones
    rarity: str
    species: str
    eye: str
    hat: str
    shiny: bool
    stats: dict[str, int]
    # Soul
    name: str
    personality: str
    # Metadata
    hatched_at: int
