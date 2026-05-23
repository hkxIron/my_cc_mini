"""沙箱配置数据类与 TOML 持久化模块。

本模块定义沙箱的配置数据结构，并提供 TOML 格式的配置文件读写功能。
对应 TypeScript 端的 sandboxTypes.ts SandboxSettingsSchema (lines 91-144)。

主要功能:
    - SandboxFilesystemConfig: 文件系统读写限制配置
    - SandboxConfig: 顶层沙箱配置（启用状态、排除命令、网络隔离等）
    - load_sandbox_config: 从 TOML 文件加载配置
    - save_sandbox_config: 将配置保存到 TOML 文件
"""

from __future__ import annotations

import sys

# 根据 Python 版本选择 TOML 解析库
# Python 3.11+ 内置 tomllib，低版本需要第三方 tomli 包
if sys.version_info >= (3, 11):
    import tomllib
else:
    try:
        import tomllib
    except ModuleNotFoundError:
        import tomli as tomllib  # type: ignore[no-redef]

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class SandboxFilesystemConfig:
    """文件系统访问限制配置。

    控制沙箱内哪些路径可读写、哪些路径被禁止访问。
    对应 SandboxFilesystemConfigSchema (sandboxTypes.ts:50-80)。

    Args:
        allow_write: 允许写入的路径列表，默认为当前目录 ["."]
        deny_write: 禁止写入的路径列表（强制只读）
        deny_read: 禁止读取的路径列表（完全隐藏）
        allow_read: 允许读取的路径列表

    Example:
        >>> fs_config = SandboxFilesystemConfig(
        ...     allow_write=["./output"],
        ...     deny_write=["./config"],
        ...     deny_read=["./secrets"],
        ... )
    """

    allow_write: list[str] = field(default_factory=lambda: ["."])
    deny_write: list[str] = field(default_factory=list)
    deny_read: list[str] = field(default_factory=list)
    allow_read: list[str] = field(default_factory=list)


@dataclass
class SandboxConfig:
    """顶层沙箱配置数据类。

    对应 SandboxSettings (sandboxTypes.ts:91-144)。

    Args:
        enabled: 是否启用沙箱
        auto_allow_bash: 沙箱启用时是否自动批准 bash 命令 (autoAllowBashIfSandboxed)
        allow_unsandboxed: 沙箱失败时是否允许回退到无沙箱执行 (allowUnsandboxedCommands)
        excluded_commands: 跳过沙箱的命令模式列表
        filesystem: 文件系统限制配置
        unshare_net: 是否隔离网络命名空间

    Example:
        >>> config = SandboxConfig(enabled=True, unshare_net=True)
        >>> config.enabled
        True
    """

    enabled: bool = False
    auto_allow_bash: bool = False
    allow_unsandboxed: bool = False
    excluded_commands: list[str] = field(default_factory=list)
    filesystem: SandboxFilesystemConfig = field(default_factory=SandboxFilesystemConfig)
    unshare_net: bool = True


def load_sandbox_config(
    config_paths: tuple[Path, ...] = (),
) -> SandboxConfig:
    """从 TOML 文件的 [sandbox] 段加载沙箱配置。

    配置优先级与 core/config.py 一致: 项目本地配置 > 用户全局配置。
    默认搜索路径: ~/.config/cc-mini/config.toml, .cc-mini.toml

    Args:
        config_paths: 自定义配置文件路径元组，为空则使用默认路径

    Returns:
        解析后的 SandboxConfig 实例

    Example:
        >>> config = load_sandbox_config()
        >>> config.enabled
        False
        >>> config = load_sandbox_config((Path("/custom/config.toml"),))
    """
    # 未指定路径时使用默认搜索路径
    if not config_paths:
        config_paths = (
            Path.home() / ".config" / "cc-mini" / "config.toml",
            Path.cwd() / ".cc-mini.toml",
        )
    merged: dict[str, Any] = {}

    # 按优先级顺序加载配置文件，后加载的会覆盖先加载的同名字段
    for p in config_paths:
        if not p.exists():
            continue
        try:
            with p.open("rb") as fh:
                data = tomllib.load(fh)
        except (tomllib.TOMLDecodeError, OSError):
            # 配置文件格式错误或读取失败时跳过
            continue
        sandbox_section = data.get("sandbox")
        if isinstance(sandbox_section, dict):
            merged.update(sandbox_section)

    return _dict_to_config(merged)


def save_sandbox_config(config: SandboxConfig, path: Path) -> None:
    """将沙箱配置保存到 TOML 文件的 [sandbox] 段。

    对应 setSandboxSettings (sandbox-adapter.ts:669-691)。
    仅更新 [sandbox] 段，通过行级操作保留文件中其他内容。

    Args:
        config: 要保存的沙箱配置实例
        path: 目标 TOML 文件路径

    Returns:
        None

    Example:
        >>> config = SandboxConfig(enabled=True)
        >>> save_sandbox_config(config, Path(".cc-mini.toml"))
    """
    sandbox_dict = _config_to_dict(config)
    sandbox_lines = _render_sandbox_section(sandbox_dict)

    # 读取原始文件内容，不存在则视为空
    if path.exists():
        try:
            original = path.read_text(encoding="utf-8")
        except OSError:
            original = ""
    else:
        original = ""

    # 替换或追加 [sandbox] 段
    new_content = _replace_sandbox_section(original, sandbox_lines)
    # 确保父目录存在
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new_content, encoding="utf-8")


def _dict_to_config(d: dict[str, Any]) -> SandboxConfig:
    """将扁平/嵌套字典转换为 SandboxConfig 实例。

    Args:
        d: 从 TOML 文件解析出的字典

    Returns:
        构造好的 SandboxConfig 实例

    Example:
        >>> _dict_to_config({"enabled": True, "unshare_net": False})
        SandboxConfig(enabled=True, ..., unshare_net=False)
    """
    fs_raw = d.get("filesystem", {})
    fs = SandboxFilesystemConfig(
        allow_write=fs_raw.get("allow_write", ["."]),
        deny_write=fs_raw.get("deny_write", []),
        deny_read=fs_raw.get("deny_read", []),
        allow_read=fs_raw.get("allow_read", []),
    )
    return SandboxConfig(
        enabled=bool(d.get("enabled", False)),
        auto_allow_bash=bool(d.get("auto_allow_bash", False)),
        allow_unsandboxed=bool(d.get("allow_unsandboxed", False)),
        excluded_commands=list(d.get("excluded_commands", [])),
        filesystem=fs,
        unshare_net=bool(d.get("unshare_net", True)),
    )


def _config_to_dict(config: SandboxConfig) -> dict[str, Any]:
    """将 SandboxConfig 实例转换为可序列化的字典。

    Args:
        config: 沙箱配置实例

    Returns:
        包含所有配置项的嵌套字典

    Example:
        >>> _config_to_dict(SandboxConfig(enabled=True))
        {'enabled': True, 'auto_allow_bash': False, ...}
    """
    return {
        "enabled": config.enabled,
        "auto_allow_bash": config.auto_allow_bash,
        "allow_unsandboxed": config.allow_unsandboxed,
        "excluded_commands": config.excluded_commands,
        "unshare_net": config.unshare_net,
        "filesystem": {
            "allow_write": config.filesystem.allow_write,
            "deny_write": config.filesystem.deny_write,
            "deny_read": config.filesystem.deny_read,
            "allow_read": config.filesystem.allow_read,
        },
    }


import re


def _render_sandbox_section(sandbox_dict: dict[str, Any]) -> str:
    """将沙箱配置字典渲染为 TOML 文本格式的 [sandbox] 段。

    Args:
        sandbox_dict: 沙箱配置字典，包含顶层标量和 filesystem 子字典

    Returns:
        格式化后的 TOML 文本字符串

    Example:
        >>> _render_sandbox_section({"enabled": True, "filesystem": {"allow_write": ["."]}})
        '[sandbox]\\nenabled = true\\n\\n[sandbox.filesystem]\\nallow_write = [\".\"]\\n'
    """
    lines: list[str] = ["[sandbox]"]
    # 先写顶层标量值（跳过嵌套字典）
    for key, val in sandbox_dict.items():
        if isinstance(val, dict):
            continue
        lines.append(_format_kv(key, val))
    # 再写 filesystem 子表
    fs = sandbox_dict.get("filesystem")
    if isinstance(fs, dict):
        lines.append("")
        lines.append("[sandbox.filesystem]")
        for key, val in fs.items():
            lines.append(_format_kv(key, val))
    return "\n".join(lines) + "\n"


def _replace_sandbox_section(original: str, new_section: str) -> str:
    """替换或追加 TOML 文本中的 [sandbox] 块，保留其他所有内容。

    使用基于行的解析: 移除所有属于 [sandbox] 或 [sandbox.*] 段的行，
    然后在原位置插入 new_section。

    Args:
        original: 原始 TOML 文件内容
        new_section: 新的 [sandbox] 段文本

    Returns:
        替换后的完整 TOML 文本

    Example:
        >>> _replace_sandbox_section("[other]\\nkey = 1\\n", "[sandbox]\\nenabled = true\\n")
        '[other]\\nkey = 1\\n\\n[sandbox]\\nenabled = true\\n'
    """
    # 空文件直接返回新段
    if not original.strip():
        return new_section

    # 匹配 TOML 段头的正则表达式
    _HEADER_RE = re.compile(r"^\[(.+)\]\s*$")

    lines = original.splitlines(keepends=True)
    kept: list[str] = []
    insert_pos: int | None = None
    in_sandbox = False

    for line in lines:
        m = _HEADER_RE.match(line)
        if m:
            header_name = m.group(1).strip()
            # 检测是否进入 sandbox 段或其子段
            if header_name == "sandbox" or header_name.startswith("sandbox."):
                in_sandbox = True
                if insert_pos is None:
                    # 记录第一次遇到 sandbox 段的位置，用于后续插入
                    insert_pos = len(kept)
                continue
            else:
                in_sandbox = False

        # 跳过 sandbox 段内的所有行
        if in_sandbox:
            continue

        kept.append(line)

    # Build result: kept lines before insert point + new section + kept lines after
    if insert_pos is not None:
        before = "".join(kept[:insert_pos]).rstrip("\n")
        after = "".join(kept[insert_pos:]).lstrip("\n")
        parts = [p for p in (before, new_section.strip(), after) if p]
        return "\n\n".join(parts) + "\n"
    else:
        # No existing [sandbox] — append
        return original.rstrip("\n") + "\n\n" + new_section


def _write_toml(data: dict[str, Any], fh: Any) -> None:
    """最小化 TOML 写入器，足以满足本项目的配置结构。

    支持: 标量值、字符串列表、以及一层嵌套表。

    Args:
        data: 要写入的配置字典
        fh: 文件句柄（需支持 write 方法）

    Returns:
        None

    Example:
        >>> import io
        >>> buf = io.StringIO()
        >>> _write_toml({"enabled": True, "filesystem": {"allow_write": ["."]}}, buf)
    """
    # 先写顶层标量和数组
    for key, val in data.items():
        if isinstance(val, dict):
            continue
        fh.write(f"{_format_kv(key, val)}\n")

    # 写入嵌套表
    for key, val in data.items():
        if not isinstance(val, dict):
            continue
        fh.write(f"\n[{key}]\n")
        for sub_key, sub_val in val.items():
            if isinstance(sub_val, dict):
                continue
            fh.write(f"{_format_kv(sub_key, sub_val)}\n")
        # 处理二级嵌套子表
        for sub_key, sub_val in val.items():
            if not isinstance(sub_val, dict):
                continue
            fh.write(f"\n[{key}.{sub_key}]\n")
            for k, v in sub_val.items():
                fh.write(f"{_format_kv(k, v)}\n")


def _format_kv(key: str, val: Any) -> str:
    """格式化单个 TOML 键值对。

    根据值的类型选择正确的 TOML 表示方式。

    Args:
        key: 键名
        val: 值（支持 bool、int、float、str、list）

    Returns:
        格式化后的 "key = value" 字符串

    Example:
        >>> _format_kv("enabled", True)
        'enabled = true'
        >>> _format_kv("name", "test")
        'name = "test"'
        >>> _format_kv("items", ["a", "b"])
        'items = ["a", "b"]'
    """
    # 注意: bool 判断必须在 int 之前，因为 Python 中 bool 是 int 的子类
    if isinstance(val, bool):
        return f"{key} = {'true' if val else 'false'}"
    if isinstance(val, int):
        return f"{key} = {val}"
    if isinstance(val, float):
        return f"{key} = {val}"
    if isinstance(val, str):
        return f'{key} = "{val}"'
    if isinstance(val, list):
        items = ", ".join(f'"{v}"' if isinstance(v, str) else str(v) for v in val)
        return f"{key} = [{items}]"
    # 兜底: 将未知类型转为字符串
    return f'{key} = "{val}"'
