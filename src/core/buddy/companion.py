"""基于用户 ID 确定性生成伙伴的核心模块。

本模块实现了伙伴生成的核心逻辑，包括：
- Mulberry32 伪随机数生成器（从种子确定性生成随机序列）
- FNV-1a 哈希算法（将字符串转为数字种子）
- 稀有度、物种、属性等的随机抽取
- 用户身份推导与伙伴重建

Port of claude-code-main/src/buddy/companion.ts

The key invariant: same userId always produces the same CompanionBones.
Bones are never persisted — they're regenerated from hash(userId) on every
read, so species renames can't break stored companions and users can't
edit their way to a legendary.
"""
from __future__ import annotations

import getpass
import math
import socket
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, Sequence

from .types import (
    ALL_SPECIES,
    BONUS_SPECIES,
    EYES,
    HATS,
    RARITIES,
    RARITY_FLOOR,
    RARITY_WEIGHTS,
    SPECIES,
    STAT_NAMES,
    Companion,
    CompanionBones,
    StoredCompanion,
)

_MASK = 0xFFFFFFFF  # 32 位无符号整数掩码，用于模拟 JavaScript 的位运算行为


# ---------------------------------------------------------------------------
# Mulberry32 — tiny seeded PRNG, good enough for picking ducks
# Exact port of companion.ts lines 16-25
# Mulberry32 — 小型种子伪随机数生成器，用于确定性地选择伙伴属性
# ---------------------------------------------------------------------------

def mulberry32(seed: int) -> Callable[[], float]:
    """创建一个基于种子的 Mulberry32 伪随机数生成器。

    Mulberry32 是一个轻量级 PRNG，相同种子始终产生相同的随机序列，
    这是确保相同用户始终获得相同伙伴的关键。

    Args:
        seed: 整数种子值

    Returns:
        一个无参数的可调用对象，每次调用返回 [0, 1) 范围的浮点数

    Example:
        >>> rng = mulberry32(12345)
        >>> rng()  # 始终返回相同的值
        0.123456...
    """
    a = seed & _MASK

    def _next() -> float:
        nonlocal a
        # 以下算术运算严格移植自 TypeScript 版本，保持位运算一致性
        a = (a | 0) & _MASK
        a = (a + 0x6D2B79F5) & _MASK
        t = ((a ^ (a >> 15)) * (1 | a)) & _MASK
        t = (t + (((t ^ (t >> 7)) * (61 | t)) & _MASK)) & _MASK
        return ((t ^ (t >> 14)) & _MASK) / 4294967296  # 除以 2^32 归一化到 [0, 1)

    return _next


# ---------------------------------------------------------------------------
# FNV-1a hash (non-Bun branch of companion.ts lines 27-37)
# FNV-1a 哈希算法：将字符串转换为 32 位整数
# ---------------------------------------------------------------------------

def hash_string(s: str) -> int:
    """使用 FNV-1a 算法将字符串哈希为 32 位无符号整数。

    FNV-1a 是一种快速、分布均匀的非加密哈希函数，
    适合用作 PRNG 的种子生成。

    Args:
        s: 待哈希的字符串

    Returns:
        32 位无符号整数哈希值

    Example:
        >>> hash_string("hello")
        1335831723
    """
    h = 2166136261  # FNV offset basis
    for ch in s:
        h ^= ord(ch)
        # Math.imul emulation: multiply then mask to 32-bit signed, then unsigned
        # 模拟 JavaScript 的 Math.imul：乘法后截断为 32 位
        h = (h * 16777619) & _MASK  # 16777619 是 FNV prime
    return h & _MASK


# ---------------------------------------------------------------------------
# Helpers（辅助函数）
# ---------------------------------------------------------------------------

def pick(rng: Callable[[], float], arr: Sequence) -> object:
    """从序列中随机选取一个元素。

    Args:
        rng: 随机数生成器函数
        arr: 候选序列

    Returns:
        序列中随机选取的一个元素

    Example:
        >>> pick(rng, ['a', 'b', 'c'])
        'b'
    """
    return arr[int(rng() * len(arr))]


def roll_rarity(rng: Callable[[], float]) -> str:
    """根据权重随机抽取稀有度等级。

    使用加权随机算法，common 概率最高，legendary 概率最低。

    Args:
        rng: 随机数生成器函数

    Returns:
        稀有度等级字符串（如 'common', 'rare' 等）

    Example:
        >>> roll_rarity(rng)
        'uncommon'
    """
    total = sum(RARITY_WEIGHTS.values())
    r = rng() * total
    # 遍历各稀有度，逐步减去其权重，首个使 r 变为负数的即为抽中结果
    for rarity in RARITIES:
        r -= RARITY_WEIGHTS[rarity]
        if r < 0:
            return rarity
    return 'common'  # 兜底返回 common


def roll_stats(rng: Callable[[], float], rarity: str) -> dict[str, int]:
    """生成伙伴的五维属性值。

    生成策略：一个峰值属性、一个低谷属性、其余分散。
    稀有度会抬高属性下限（floor）。

    Args:
        rng: 随机数生成器函数
        rarity: 稀有度等级，影响属性下限

    Returns:
        属性名到属性值的字典

    Example:
        >>> roll_stats(rng, 'rare')
        {'DEBUGGING': 78, 'PATIENCE': 20, 'CHAOS': 45, 'WISDOM': 52, 'SNARK': 60}
    """
    floor = RARITY_FLOOR[rarity]
    peak = pick(rng, STAT_NAMES)  # 随机选取峰值属性
    dump = pick(rng, STAT_NAMES)  # 随机选取低谷属性
    # 确保峰值和低谷不是同一个属性
    while dump == peak:
        dump = pick(rng, STAT_NAMES)

    stats: dict[str, int] = {}
    for name in STAT_NAMES:
        if name == peak:
            # 峰值属性：基础值 + 50 + 随机浮动，上限 100
            stats[name] = min(100, floor + 50 + int(rng() * 30))
        elif name == dump:
            # 低谷属性：基础值 - 10 + 较小随机浮动，下限 1
            stats[name] = max(1, floor - 10 + int(rng() * 15))
        else:
            # 普通属性：基础值 + 中等随机浮动
            stats[name] = floor + int(rng() * 40)
    return stats


# ---------------------------------------------------------------------------
# Roll（抽取核心逻辑）
# ---------------------------------------------------------------------------

# 盐值：与用户 ID 拼接后再哈希，防止直接推算
SALT = 'friend-2026-401'


@dataclass(frozen=True)
class Roll:
    """抽取结果，包含伙伴骨架和灵感种子。

    Attributes:
        bones: 伙伴骨架数据
        inspiration_seed: 用于其他衍生随机需求的种子
    """
    bones: CompanionBones
    inspiration_seed: int


def _roll_from(rng: Callable[[], float], species_pool: Sequence = SPECIES) -> Roll:
    """从给定的 RNG 和物种池执行一次完整的伙伴抽取。

    Args:
        rng: 随机数生成器函数
        species_pool: 可选物种池

    Returns:
        包含骨架和灵感种子的 Roll 实例

    Example:
        >>> r = _roll_from(mulberry32(42))
        >>> r.bones.species
        'cat'
    """
    rarity = roll_rarity(rng)
    bones = CompanionBones(
        rarity=rarity,
        species=pick(rng, species_pool),
        eye=pick(rng, EYES),
        hat='none' if rarity == 'common' else pick(rng, HATS),  # common 稀有度不配帽子
        shiny=rng() < 0.01,  # 1% 概率为闪光
        stats=roll_stats(rng, rarity),
    )
    return Roll(bones=bones, inspiration_seed=int(rng() * 1e9))


@lru_cache(maxsize=1)
def roll(user_id: str) -> Roll:
    """基于用户 ID 执行确定性伙伴抽取（带缓存）。

    相同的 user_id 始终返回相同的结果。使用 lru_cache 避免重复计算。

    Args:
        user_id: 用户唯一标识

    Returns:
        包含骨架和灵感种子的 Roll 实例

    Example:
        >>> r = roll("testuser@hostname")
        >>> r.bones.rarity
        'common'
    """
    key = user_id + SALT
    # 如果用户 ID 中包含彩蛋物种名称，则启用完整物种池
    pool = ALL_SPECIES if any(b in user_id.lower() for b in BONUS_SPECIES) else SPECIES
    return _roll_from(mulberry32(hash_string(key)), species_pool=pool)


def roll_with_seed(seed: str) -> Roll:
    """基于自定义种子执行伙伴抽取（不带缓存，用于多伙伴场景）。

    Args:
        seed: 自定义种子字符串

    Returns:
        包含骨架和灵感种子的 Roll 实例

    Example:
        >>> r = roll_with_seed("buddy-new-abc123")
        >>> r.bones.species
        'blob'
    """
    pool = ALL_SPECIES if any(b in seed.lower() for b in BONUS_SPECIES) else SPECIES
    return _roll_from(mulberry32(hash_string(seed)), species_pool=pool)


# ---------------------------------------------------------------------------
# User identity（用户身份推导）
# ---------------------------------------------------------------------------

def companion_user_id() -> str:
    """推导稳定的用户身份标识，用于伙伴生成。

    由于 mini-claude 没有 OAuth 登录，使用 username@hostname 作为种子。
    同一用户在同一机器上始终获得相同伙伴。

    可通过设置 CC_MINI_BUDDY_SEED 环境变量覆盖（适用于测试场景）。

    Args:
        无

    Returns:
        用户身份字符串

    Example:
        >>> companion_user_id()
        "john@my-laptop"
    """
    import os
    override = os.environ.get('CC_MINI_BUDDY_SEED')
    if override:
        return override
    try:
        return f"{getpass.getuser()}@{socket.gethostname()}"
    except Exception:
        return 'anon'  # 获取失败时返回匿名标识


# ---------------------------------------------------------------------------
# Get companion (merge stored soul + regenerated bones)
# 获取伙伴：合并磁盘存储的灵魂与重新生成的骨架
# ---------------------------------------------------------------------------

def _companion_from_stored(
    stored_name: str,
    stored_personality: str,
    stored_hatched_at: int,
    seed: str,
) -> Companion:
    """从存储数据和种子重建完整的 Companion 实例。

    骨架从种子重新生成，灵魂从存储数据加载，两者合并为完整伙伴。

    Args:
        stored_name: 存储的伙伴名字
        stored_personality: 存储的性格描述
        stored_hatched_at: 存储的孵化时间戳（毫秒）
        seed: 用于重新生成骨架的种子

    Returns:
        完整的 Companion 实例

    Example:
        >>> comp = _companion_from_stored("Pixel", "A curious cat.", 1700000000000, "seed123")
        >>> comp.species
        'cat'
    """
    bones = roll_with_seed(seed).bones
    return Companion(
        rarity=bones.rarity,
        species=bones.species,
        eye=bones.eye,
        hat=bones.hat,
        shiny=bones.shiny,
        stats=bones.stats,
        name=stored_name,
        personality=stored_personality,
        hatched_at=stored_hatched_at,
    )


def get_companion() -> Companion | None:
    """获取当前活跃的完整伙伴实例，若未孵化过则返回 None。

    从存储中加载灵魂数据，从种子重建骨架数据，合并返回。

    Args:
        无

    Returns:
        完整的 Companion 实例，或 None（未孵化过）

    Example:
        >>> comp = get_companion()
        >>> if comp:
        ...     print(comp.name)
    """
    from .storage import load_stored_companion, load_active_seed

    stored = load_stored_companion()
    if stored is None:
        return None
    seed = load_active_seed()
    if not seed:
        # 兼容旧版数据：无种子时退回到默认种子
        seed = companion_user_id() + SALT
    return _companion_from_stored(
        stored.name, stored.personality, stored.hatched_at, seed,
    )


def get_all_companions() -> list[Companion]:
    """获取所有已孵化的伙伴列表（骨架从各自种子重新生成）。

    Args:
        无

    Returns:
        Companion 实例列表

    Example:
        >>> companions = get_all_companions()
        >>> len(companions)
        3
    """
    from .storage import load_all_stored_companions

    result = []
    for sc in load_all_stored_companions():
        # 每个伙伴使用各自的种子重建骨架
        seed = sc.seed or (companion_user_id() + SALT)
        result.append(_companion_from_stored(
            sc.name, sc.personality, sc.hatched_at, seed,
        ))
    return result
