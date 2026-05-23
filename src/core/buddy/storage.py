"""伙伴持久化存储模块——JSON 文件存储于 ~/.config/mini-claude/companion.json

本模块负责伙伴数据的读写、格式迁移和多伙伴管理，包括：
- 单伙伴/多伙伴数据的加载和保存
- 旧格式（单伙伴扁平结构）到新格式（多伙伴列表）的自动迁移
- 活跃伙伴切换
- 静音状态管理

Supports multiple companions. The JSON structure is:
{
  "active": 0,
  "muted": false,
  "companions": [
    {"name": "...", "personality": "...", "hatchedAt": ..., "seed": "..."},
    ...
  ]
}

Old single-companion format (flat object with name/personality/hatchedAt) is
auto-migrated on first read.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .types import CompanionSoul, StoredCompanion, StoredCompanionWithSeed

# 配置目录和伙伴数据文件路径
_CONFIG_DIR = Path.home() / ".config" / "mini-claude"
_COMPANION_FILE = _CONFIG_DIR / "companion.json"


def _ensure_dir() -> None:
    """确保配置目录存在，不存在则递归创建。

    Args:
        无

    Returns:
        None

    Example:
        >>> _ensure_dir()  # 创建 ~/.config/mini-claude/ 目录
    """
    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)


def _read_data(path: Path | None = None) -> dict | None:
    """从磁盘读取并返回原始 JSON 数据。

    如果文件不存在或格式损坏，返回 None。

    Args:
        path: 可选的自定义文件路径（默认使用 _COMPANION_FILE）

    Returns:
        解析后的字典数据，或 None（文件缺失/损坏时）

    Example:
        >>> data = _read_data()
        >>> if data:
        ...     print(data["companions"])
    """
    fp = path or _COMPANION_FILE
    if not fp.exists():
        return None
    try:
        return json.loads(fp.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, TypeError):
        return None  # 文件损坏时安全返回 None


def _write_data(data: dict, path: Path | None = None) -> None:
    """将数据字典写入磁盘为 JSON 格式。

    自动创建父目录（如果不存在）。

    Args:
        data: 要写入的字典数据
        path: 可选的自定义文件路径

    Returns:
        None

    Example:
        >>> _write_data({"active": 0, "companions": []})
    """
    fp = path or _COMPANION_FILE
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _migrate_if_needed(data: dict, default_seed: str, path: Path | None = None) -> dict:
    """如需要，将旧版扁平格式就地迁移为新版多伙伴列表格式。

    旧格式：{name, personality, hatchedAt, muted?}
    新格式：{active, muted, companions: [{name, personality, hatchedAt, seed}, ...]}

    Args:
        data: 原始数据字典
        default_seed: 用于旧数据迁移的默认种子
        path: 可选的自定义文件路径（迁移后写回）

    Returns:
        迁移后的数据字典（如已是新格式则原样返回）

    Example:
        >>> old_data = {"name": "Buddy", "personality": "...", "hatchedAt": 123}
        >>> new_data = _migrate_if_needed(old_data, "seed123")
        >>> "companions" in new_data
        True
    """
    if "companions" in data:
        return data  # already new format 已是新格式，无需迁移

    # Old format: flat {name, personality, hatchedAt, muted?}
    # 旧版扁平格式检测
    if "name" not in data:
        return data

    new_data = {
        "active": 0,
        "muted": data.get("muted", False),
        "companions": [
            {
                "name": data["name"],
                "personality": data["personality"],
                "hatchedAt": data["hatchedAt"],
                "seed": default_seed,
            }
        ],
    }
    _write_data(new_data, path)  # 迁移后立即持久化
    return new_data


def _default_seed() -> str:
    """构建原始伙伴的默认种子（与 companion.py 的逻辑一致）。

    Args:
        无

    Returns:
        默认种子字符串（user_id + SALT）

    Example:
        >>> _default_seed()
        'john@my-laptop friend-2026-401'
    """
    from .companion import companion_user_id, SALT
    return companion_user_id() + SALT


# ---------------------------------------------------------------------------
# Public API（公开接口）
# ---------------------------------------------------------------------------


def load_stored_companion(path: Path | None = None) -> StoredCompanion | None:
    """从磁盘加载当前活跃的存储伙伴数据。

    如果未孵化过任何伙伴或数据损坏，返回 None。
    自动触发旧格式迁移。

    Args:
        path: 可选的自定义文件路径（用于测试）

    Returns:
        StoredCompanion 实例，或 None

    Example:
        >>> stored = load_stored_companion()
        >>> if stored:
        ...     print(stored.name)
    """
    data = _read_data(path)
    if data is None:
        return None
    try:
        data = _migrate_if_needed(data, _default_seed(), path)
        companions = data.get("companions", [])
        active = data.get("active", 0)
        # 校验活跃索引有效性
        if not companions or active >= len(companions):
            return None
        c = companions[active]
        return StoredCompanion(
            name=c["name"],
            personality=c["personality"],
            hatched_at=c["hatchedAt"],
        )
    except (KeyError, TypeError, IndexError):
        return None  # 数据格式异常时安全返回 None


def load_active_seed(path: Path | None = None) -> str | None:
    """加载当前活跃伙伴的种子字符串。

    Args:
        path: 可选的自定义文件路径

    Returns:
        种子字符串，或 None（无伙伴/数据异常时）

    Example:
        >>> seed = load_active_seed()
        >>> print(seed)
        'john@my-laptop friend-2026-401'
    """
    data = _read_data(path)
    if data is None:
        return None
    try:
        data = _migrate_if_needed(data, _default_seed(), path)
        companions = data.get("companions", [])
        active = data.get("active", 0)
        if not companions or active >= len(companions):
            return None
        return companions[active].get("seed", "")
    except (KeyError, TypeError, IndexError):
        return None


def save_stored_companion(
    soul: CompanionSoul, path: Path | None = None
) -> StoredCompanion:
    """将伙伴灵魂数据保存到磁盘（首次孵化/原始孵化场景）。

    使用默认种子（基于用户 ID），如果已有伙伴列表则追加，
    否则创建新的数据结构。新伙伴自动成为活跃伙伴。

    Args:
        soul: 伙伴灵魂数据（名字和性格）
        path: 可选的自定义文件路径

    Returns:
        保存后的 StoredCompanion 实例

    Example:
        >>> soul = CompanionSoul(name="Pixel", personality="A curious cat.")
        >>> stored = save_stored_companion(soul)
        >>> stored.name
        'Pixel'
    """
    fp = path or _COMPANION_FILE
    seed = _default_seed()
    hatched_at = int(time.time() * 1000)  # 毫秒级时间戳
    entry = {
        "name": soul.name,
        "personality": soul.personality,
        "hatchedAt": hatched_at,
        "seed": seed,
    }

    data = _read_data(fp)
    if data and "companions" in data:
        # 已有伙伴列表时追加
        data["companions"].append(entry)
        data["active"] = len(data["companions"]) - 1  # 新伙伴设为活跃
    else:
        # 首次创建数据结构
        data = {
            "active": 0,
            "muted": False,
            "companions": [entry],
        }
    _write_data(data, fp)
    return StoredCompanion(
        name=soul.name,
        personality=soul.personality,
        hatched_at=hatched_at,
    )


def save_new_companion(
    soul: CompanionSoul, seed: str, path: Path | None = None
) -> StoredCompanion:
    """将新伙伴追加到收藏列表并设为活跃。

    与 save_stored_companion 不同，此方法接受自定义种子，
    用于 /buddy new 命令生成额外伙伴的场景。

    Args:
        soul: 伙伴灵魂数据
        seed: 自定义种子字符串（用于后续重建骨架）
        path: 可选的自定义文件路径

    Returns:
        保存后的 StoredCompanion 实例

    Example:
        >>> soul = CompanionSoul(name="Nova", personality="A daring explorer.")
        >>> stored = save_new_companion(soul, "buddy-new-uuid-123")
    """
    fp = path or _COMPANION_FILE
    hatched_at = int(time.time() * 1000)
    entry = {
        "name": soul.name,
        "personality": soul.personality,
        "hatchedAt": hatched_at,
        "seed": seed,
    }

    data = _read_data(fp)
    if data is None:
        data = {"active": 0, "muted": False, "companions": []}
    elif "companions" not in data:
        # 旧格式数据先迁移
        data = _migrate_if_needed(data, _default_seed(), fp)

    data["companions"].append(entry)
    data["active"] = len(data["companions"]) - 1  # 新伙伴自动激活
    _write_data(data, fp)
    return StoredCompanion(
        name=soul.name,
        personality=soul.personality,
        hatched_at=hatched_at,
    )


def load_all_stored_companions(path: Path | None = None) -> list[StoredCompanionWithSeed]:
    """加载所有已存储的伙伴数据（含种子信息）。

    Args:
        path: 可选的自定义文件路径

    Returns:
        StoredCompanionWithSeed 实例列表（可能为空）

    Example:
        >>> companions = load_all_stored_companions()
        >>> for c in companions:
        ...     print(f"{c.name} (seed={c.seed})")
    """
    data = _read_data(path)
    if data is None:
        return []
    try:
        data = _migrate_if_needed(data, _default_seed(), path)
        result = []
        for c in data.get("companions", []):
            result.append(StoredCompanionWithSeed(
                name=c["name"],
                personality=c["personality"],
                hatched_at=c["hatchedAt"],
                seed=c.get("seed", ""),
            ))
        return result
    except (KeyError, TypeError):
        return []


def load_active_index(path: Path | None = None) -> int:
    """返回当前活跃伙伴的索引（0-based）。

    Args:
        path: 可选的自定义文件路径

    Returns:
        活跃伙伴索引，默认为 0

    Example:
        >>> load_active_index()
        0
    """
    data = _read_data(path)
    if data is None:
        return 0
    data = _migrate_if_needed(data, _default_seed(), path)
    return data.get("active", 0)


def save_active_index(index: int, path: Path | None = None) -> bool:
    """设置活跃伙伴索引。

    会校验索引是否在有效范围内，无效则不执行。

    Args:
        index: 目标索引（0-based）
        path: 可选的自定义文件路径

    Returns:
        操作是否成功（True=成功，False=索引无效或文件不存在）

    Example:
        >>> save_active_index(2)
        True
    """
    fp = path or _COMPANION_FILE
    data = _read_data(fp)
    if data is None:
        return False
    data = _migrate_if_needed(data, _default_seed(), fp)
    companions = data.get("companions", [])
    # 校验索引有效性
    if index < 0 or index >= len(companions):
        return False
    data["active"] = index
    _write_data(data, fp)
    return True


def load_companion_muted(path: Path | None = None) -> bool:
    """检查伙伴反应是否被静音。

    Args:
        path: 可选的自定义文件路径

    Returns:
        True 表示已静音，False 表示未静音

    Example:
        >>> load_companion_muted()
        False
    """
    data = _read_data(path)
    if data is None:
        return False
    data = _migrate_if_needed(data, _default_seed(), path)
    return bool(data.get("muted", False))


def save_companion_muted(muted: bool, path: Path | None = None) -> None:
    """切换伙伴静音标志。

    Args:
        muted: True 为静音，False 为取消静音
        path: 可选的自定义文件路径

    Returns:
        None

    Example:
        >>> save_companion_muted(True)
    """
    fp = path or _COMPANION_FILE
    data = _read_data(fp)
    if data is None:
        return  # 无数据文件时不执行操作
    data = _migrate_if_needed(data, _default_seed(), fp)
    data["muted"] = muted
    _write_data(data, fp)
