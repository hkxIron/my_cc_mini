"""
配置模块：管理 cc-mini 应用的所有配置项。

本模块负责：
- 从多种来源（命令行参数、环境变量、TOML 配置文件）加载配置
- 配置项的优先级：命令行 > 环境变量 > 配置文件 > 默认值
- 模型名称解析与别名映射
- 模型最大 token 数限制查询
- 提供商推断与验证

配置文件搜索路径（按优先级）：
1. 命令行 --config 指定的路径
2. ~/.config/cc-mini/config.toml
3. 当前目录下的 .cc-mini.toml

典型用法:
    from argparse import Namespace
    args = Namespace(config=None, model=None, provider=None, ...)
    config = load_app_config(args)
    print(config.model, config.provider)
"""

from __future__ import annotations

import os
import sys

if sys.version_info >= (3, 11):
    import tomllib
else:
    try:
        import tomllib
    except ModuleNotFoundError:
        import tomli as tomllib  # type: ignore[no-redef]
from argparse import Namespace
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from .llm import (
    default_companion_model,
    default_max_tokens_for_provider,
    default_model_for_provider,
    validate_provider,
)

# 加载 .env 文件中的环境变量
load_dotenv()

#DEFAULT_PROVIDER = "anthropic"
#DEFAULT_MODEL = default_model_for_provider(DEFAULT_PROVIDER)

# 默认使用 OpenAI 兼容接口
DEFAULT_PROVIDER = "openai"
DEFAULT_MODEL = default_model_for_provider(DEFAULT_PROVIDER)

# Anthropic 模型的默认最大输出 token 数
_ANTHROPIC_FALLBACK_MAX_TOKENS = 32000
# OpenAI 模型的默认最大输出 token 数
_OPENAI_FALLBACK_MAX_TOKENS = default_max_tokens_for_provider("openai")

# 模型别名映射表，允许用户使用简短名称
_MODEL_ALIASES = {
    "sonnet": "claude-sonnet-4-6",
    "opus": "claude-opus-4-6",
    "haiku": "claude-haiku-4-5-20251001",
    "best": "claude-opus-4-6",
    "claude-opus-4.6": "claude-opus-4-6",
    "claude-opus-4.5": "claude-opus-4-5",
    "claude-opus-4.1": "claude-opus-4-1",
    "claude-opus-4": "claude-opus-4",
    "claude-sonnet-4.6": "claude-sonnet-4-6",
    "claude-sonnet-4.5": "claude-sonnet-4-5",
    "claude-sonnet-4": "claude-sonnet-4",
    "claude-3.7-sonnet": "claude-3-7-sonnet",
    "claude-3.5-sonnet": "claude-3-5-sonnet",
    "claude-3.5-haiku": "claude-3-5-haiku",
    "claude-3-haiku": "claude-3-haiku",
}

# First prefix match wins. Values from official getModelMaxOutputTokens().
# 模型最大输出 token 数查找表，按前缀匹配（第一个匹配项生效）
_MODEL_MAX_TOKENS = (
    ("claude-opus-4-6", 64000),
    ("claude-sonnet-4-6", 32000),
    ("claude-opus-4-5", 32000),
    ("claude-sonnet-4-5", 32000),
    ("claude-sonnet-4", 32000),
    ("claude-haiku-4", 32000),
    ("claude-opus-4-1", 32000),
    ("claude-opus-4", 32000),
    ("claude-3-7-sonnet", 32000),
    ("claude-3-5-sonnet", 8192),
    ("claude-3-5-haiku", 8192),
    ("claude-3-haiku", 4096),
)

# 环境变量名称常量
_ENV_MODEL = "CC_MINI_MODEL"
_ENV_MAX_TOKENS = "CC_MINI_MAX_TOKENS"
_ENV_MEMORY_DIR = "CC_MINI_MEMORY_DIR"
_ENV_PROVIDER = "CC_MINI_PROVIDER"
_ENV_EFFORT = "CC_MINI_EFFORT"
_ENV_BUDDY_MODEL = "CC_MINI_BUDDY_MODEL"

# 默认配置文件搜索路径
_DEFAULT_CONFIG_PATHS = (
    Path.home() / ".config" / "cc-mini" / "config.toml",
    Path.cwd() / ".cc-mini.toml",
)


@dataclass(frozen=True)
class AppConfig:
    """
    应用配置数据类，包含 cc-mini 运行所需的全部配置项。

    Attributes:
        provider: LLM 提供商名称 ("anthropic" 或 "openai")
        api_key: API 密钥
        base_url: API 基础 URL
        model: 主模型名称
        max_tokens: 最大输出 token 数
        effort: 推理努力程度 ("low"/"medium"/"high")
        buddy_model: 伴侣模型名称（用于摘要等辅助任务）
        memory_dir: 记忆文件存储目录
        dream_interval_hours: 自动 dream（整理记忆）的间隔小时数
        dream_min_sessions: 触发 dream 所需的最小会话数
        auto_dream: 是否启用自动 dream
        config_paths: 已加载的配置文件路径元组

    Example:
        >>> config = AppConfig(provider="openai", api_key="sk-xxx",
        ...     base_url=None, model="deepseek-v3.2", max_tokens=8192)
    """
    provider: str
    api_key: str | None
    base_url: str | None
    model: str
    max_tokens: int
    effort: str | None = None
    buddy_model: str | None = None
    memory_dir: Path = Path.home() / ".mini-claude" / "memory"
    dream_interval_hours: float = 24.0
    dream_min_sessions: int = 5
    auto_dream: bool = True
    config_paths: tuple[Path, ...] = ()


def resolve_model(model: str | None, provider: str = DEFAULT_PROVIDER) -> str:
    """
    解析模型名称，处理别名映射。

    对于 Anthropic 提供商，支持别名（如 "sonnet" -> "claude-sonnet-4-6"）。
    对于其他提供商，直接返回去除首尾空白的模型名称。

    Args:
        model: 模型名称或别名，为 None/空则返回提供商的默认模型
        provider: LLM 提供商名称

    Returns:
        解析后的完整模型名称

    Example:
        >>> resolve_model("sonnet", provider="anthropic")
        "claude-sonnet-4-6"
        >>> resolve_model("deepseek-v3.2", provider="openai")
        "deepseek-v3.2"
        >>> resolve_model(None, provider="openai")
        "deepseek-v3.2"
    """
    provider = validate_provider(provider)
    if not model:
        return default_model_for_provider(provider)
    normalized = model.strip()
    # 仅 Anthropic 提供商支持别名映射
    if provider != "anthropic":
        return normalized
    return _MODEL_ALIASES.get(normalized, normalized)


def default_max_tokens_for_model(
    model: str | None,
    provider: str = DEFAULT_PROVIDER,
) -> int:
    """
    根据模型名称查询其最大输出 token 数限制。

    通过前缀匹配在预定义表中查找对应的限制值。
    若未找到匹配项，返回该提供商的默认最大值。

    Args:
        model: 模型名称
        provider: LLM 提供商名称

    Returns:
        最大输出 token 数

    Example:
        >>> default_max_tokens_for_model("claude-opus-4-6", provider="anthropic")
        64000
        >>> default_max_tokens_for_model("gpt-4o", provider="openai")
        16384
        >>> default_max_tokens_for_model("unknown-model", provider="openai")
        8192
    """
    provider = validate_provider(provider)
    resolved = resolve_model(model, provider=provider)
    if provider == "openai":
        # OpenAI 系列模型的 token 限制查找表
        openai_limits = (
            ("gpt-5", 8192),
            ("gpt-4.1", 16384),
            ("gpt-4o", 16384),
            ("o1", 32768),
            ("o3", 32768),
            ("o4", 32768),
        )
        for prefix, limit in openai_limits:
            if resolved.startswith(prefix):
                return limit
        return _OPENAI_FALLBACK_MAX_TOKENS

    # Anthropic 系列模型通过前缀匹配
    for prefix, limit in _MODEL_MAX_TOKENS:
        if resolved.startswith(prefix):
            return limit
    return _ANTHROPIC_FALLBACK_MAX_TOKENS


def load_app_config(args: Namespace) -> AppConfig:
    """
    从命令行参数、环境变量和配置文件加载完整应用配置。

    优先级（从高到低）：命令行参数 > 环境变量 > 配置文件 > 默认值。

    Args:
        args: 命令行参数解析结果（argparse.Namespace）

    Returns:
        填充完整的 AppConfig 实例

    Raises:
        ValueError: 当配置值无效时（如 max_tokens 非正整数）

    Example:
        >>> from argparse import Namespace
        >>> args = Namespace(config=None, model=None, provider=None,
        ...     max_tokens=None, api_key=None, base_url=None)
        >>> config = load_app_config(args)
        >>> config.provider
        "openai"
    """
    # 加载配置文件
    file_values, config_paths = _load_file_values(args.config)
    # 加载环境变量
    env_values = _load_env_values()

    # 确定提供商：命令行 > 环境变量 > 配置文件 > 推断
    raw_provider = (
        getattr(args, "provider", None)
        or env_values.get("provider")
        or file_values["top"].get("provider")
    )
    provider = validate_provider(
        raw_provider or _infer_provider(file_values["providers"])
    )

    # 获取选定提供商的配置区段
    selected_provider_values = file_values["providers"].get(provider, {})
    selected_env_values = _provider_env_values(env_values, provider)

    def _file_value(key: str) -> Any:
        """从顶层配置或提供商区段中获取值。"""
        if key in file_values["top"]:
            return file_values["top"][key]
        return selected_provider_values.get(key)

    # 解析模型名称
    raw_model = args.model or env_values.get("model") or _file_value("model")
    model = resolve_model(raw_model, provider=provider)

    # 解析 max_tokens
    raw_max_tokens = (
        args.max_tokens
        if args.max_tokens is not None
        else env_values.get("max_tokens", _file_value("max_tokens"))
    )
    max_tokens = _parse_max_tokens(
        raw_max_tokens,
        default=default_max_tokens_for_model(model, provider=provider),
    )

    # 解析 effort 推理努力程度
    raw_effort = getattr(args, "effort", None)
    if raw_effort is None:
        raw_effort = env_values.get("effort", _file_value("effort"))
    effort = _parse_effort(raw_effort)

    # 解析伴侣模型
    raw_buddy_model = getattr(args, "buddy_model", None)
    if raw_buddy_model is None:
        raw_buddy_model = env_values.get("buddy_model", _file_value("buddy_model"))
    buddy_model = resolve_model(raw_buddy_model, provider=provider) if raw_buddy_model else None

    # 解析记忆目录
    raw_memory_dir = (
        getattr(args, "memory_dir", None)
        or env_values.get("memory_dir")
        or _file_value("memory_dir")
    )
    memory_dir = Path(raw_memory_dir).expanduser() if raw_memory_dir else Path.home() / ".mini-claude" / "memory"

    # 解析 dream 相关配置
    raw_dream_interval = getattr(args, "dream_interval", None)
    if raw_dream_interval is None:
        raw_dream_interval = env_values.get("dream_interval_hours", _file_value("dream_interval_hours"))
    dream_interval = float(raw_dream_interval) if raw_dream_interval is not None else 24.0

    raw_dream_min = getattr(args, "dream_min_sessions", None)
    if raw_dream_min is None:
        raw_dream_min = env_values.get("dream_min_sessions", _file_value("dream_min_sessions"))
    dream_min_sessions = int(raw_dream_min) if raw_dream_min is not None else 5
    auto_dream = True
    raw_auto_dream = env_values.get("auto_dream", _file_value("auto_dream"))
    if raw_auto_dream is not None:
        # "false"、"0"、"no" 视为禁用
        auto_dream = str(raw_auto_dream).lower() not in ("false", "0", "no")
    if getattr(args, "no_auto_dream", False):
        auto_dream = False

    return AppConfig(
        provider=provider,
        api_key=args.api_key or selected_env_values.get("api_key") or _file_value("api_key"),
        base_url=args.base_url or selected_env_values.get("base_url") or _file_value("base_url"),
        model=model,
        max_tokens=max_tokens,
        effort=effort,
        buddy_model=buddy_model or default_companion_model(provider, model),
        memory_dir=memory_dir,
        dream_interval_hours=dream_interval,
        dream_min_sessions=dream_min_sessions,
        auto_dream=auto_dream,
        config_paths=config_paths,
    )


def _load_file_values(explicit_path: str | None) -> tuple[dict[str, Any], tuple[Path, ...]]:
    """
    加载配置文件内容。

    若指定了显式路径则只加载该文件；否则依次查找默认路径。

    Args:
        explicit_path: 用户指定的配置文件路径，为 None 则搜索默认路径

    Returns:
        二元组：(配置值字典, 已加载的文件路径元组)

    Raises:
        ValueError: 当显式指定的文件不存在时

    Example:
        >>> values, paths = _load_file_values(None)
        >>> values["top"]
        {}
    """
    values: dict[str, Any] = {
        "top": {},
        "providers": {"anthropic": {}, "openai": {}},
    }
    loaded_paths: list[Path] = []

    if explicit_path:
        path = Path(explicit_path).expanduser()
        if not path.exists():
            raise ValueError(f"Config file not found: {path}")
        _merge_file_values(values, _read_config_file(path))
        loaded_paths.append(path)
        return values, tuple(loaded_paths)

    # 遍历默认配置文件路径
    for path in _DEFAULT_CONFIG_PATHS:
        if not path.exists():
            continue
        _merge_file_values(values, _read_config_file(path))
        loaded_paths.append(path)

    return values, tuple(loaded_paths)


def _read_config_file(path: Path) -> dict[str, Any]:
    """
    读取并解析单个 TOML 配置文件。

    Args:
        path: 配置文件路径

    Returns:
        解析后的配置值字典，包含 "top" 和 "providers" 两个子字典

    Raises:
        ValueError: 当 TOML 格式无效或文件读取失败时

    Example:
        >>> values = _read_config_file(Path("~/.config/cc-mini/config.toml"))
        >>> values["top"].get("model")
        "claude-sonnet-4"
    """
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"Invalid TOML in config file {path}: {exc}") from exc
    except OSError as exc:
        raise ValueError(f"Could not read config file {path}: {exc}") from exc

    values: dict[str, Any] = {
        "top": {},
        "providers": {"anthropic": {}, "openai": {}},
    }

    # 提取各提供商的配置区段
    for provider in ("anthropic", "openai"):
        section = data.get(provider, {})
        if isinstance(section, dict):
            values["providers"][provider].update(section)

    # 提取顶层配置项
    for key in (
        "provider",
        "api_key",
        "base_url",
        "model",
        "max_tokens",
        "effort",
        "buddy_model",
        "memory_dir",
        "dream_interval_hours",
        "dream_min_sessions",
        "auto_dream",
    ):
        if key in data:
            values["top"][key] = data[key]

    return values


def _load_env_values() -> dict[str, Any]:
    """
    从环境变量中加载配置值。

    读取的环境变量包括：
    - CC_MINI_PROVIDER: 提供商
    - OPENAI_API_KEY / ANTHROPIC_API_KEY: API 密钥
    - OPENAI_BASE_URL / ANTHROPIC_BASE_URL: API 基础 URL
    - CC_MINI_MODEL: 模型名称
    - CC_MINI_MAX_TOKENS: 最大 token 数
    - CC_MINI_MEMORY_DIR: 记忆目录
    - CC_MINI_EFFORT: 推理努力程度
    - CC_MINI_BUDDY_MODEL: 伴侣模型

    Returns:
        从环境变量中提取的配置值字典

    Example:
        >>> os.environ["CC_MINI_MODEL"] = "gpt-4o"
        >>> values = _load_env_values()
        >>> values["model"]
        "gpt-4o"
    """
    values: dict[str, Any] = {}
    if os.getenv(_ENV_PROVIDER):
        values["provider"] = os.environ[_ENV_PROVIDER]
    if os.getenv("OPENAI_API_KEY"):
        values["openai_api_key"] = os.environ["OPENAI_API_KEY"]
    if os.getenv("OPENAI_BASE_URL"):
        values["openai_base_url"] = os.environ["OPENAI_BASE_URL"]
    if os.getenv("ANTHROPIC_API_KEY"):
        values["anthropic_api_key"] = os.environ["ANTHROPIC_API_KEY"]
    if os.getenv("ANTHROPIC_BASE_URL"):
        values["anthropic_base_url"] = os.environ["ANTHROPIC_BASE_URL"]
    if os.getenv(_ENV_MODEL):
        values["model"] = os.environ[_ENV_MODEL]
    if os.getenv(_ENV_MAX_TOKENS):
        values["max_tokens"] = os.environ[_ENV_MAX_TOKENS]
    if os.getenv(_ENV_MEMORY_DIR):
        values["memory_dir"] = os.environ[_ENV_MEMORY_DIR]
    if os.getenv(_ENV_EFFORT):
        values["effort"] = os.environ[_ENV_EFFORT]
    if os.getenv(_ENV_BUDDY_MODEL):
        values["buddy_model"] = os.environ[_ENV_BUDDY_MODEL]
    return values


def _parse_max_tokens(raw_value: Any, default: int) -> int:
    """
    解析并验证 max_tokens 配置值。

    Args:
        raw_value: 原始配置值，可能是字符串、整数或 None
        default: 默认值（当 raw_value 为 None 时使用）

    Returns:
        验证通过的正整数

    Raises:
        ValueError: 当值无法转为整数或不是正整数时

    Example:
        >>> _parse_max_tokens("4096", default=8192)
        4096
        >>> _parse_max_tokens(None, default=8192)
        8192
    """
    if raw_value is None:
        return default

    try:
        value = int(raw_value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid max_tokens value: {raw_value!r}") from exc

    if value <= 0:
        raise ValueError("max_tokens must be a positive integer")
    return value


def _parse_effort(raw_value: Any) -> str | None:
    """
    解析并验证 effort（推理努力程度）配置值。

    Args:
        raw_value: 原始配置值

    Returns:
        标准化后的 effort 字符串，或 None

    Raises:
        ValueError: 当值不是 "low"/"medium"/"high" 之一时

    Example:
        >>> _parse_effort("High")
        "high"
        >>> _parse_effort(None)
        None
    """
    if raw_value is None:
        return None
    normalized = str(raw_value).strip().lower()
    if normalized not in ("low", "medium", "high"):
        raise ValueError("effort must be one of: low, medium, high")
    return normalized


def _infer_provider(provider_values: dict[str, dict[str, Any]]) -> str:
    """
    根据配置文件中各提供商区段的存在情况推断默认提供商。

    如果只有 openai 区段有配置而 anthropic 区段为空，则推断使用 openai。
    否则使用全局默认提供商。

    Args:
        provider_values: 各提供商的配置字典

    Returns:
        推断出的提供商名称

    Example:
        >>> _infer_provider({"openai": {"api_key": "sk-xxx"}, "anthropic": {}})
        "openai"
    """
    openai_values = provider_values.get("openai", {})
    anthropic_values = provider_values.get("anthropic", {})
    if openai_values and not anthropic_values:
        return "openai"
    return DEFAULT_PROVIDER


def _merge_file_values(target: dict[str, Any], incoming: dict[str, Any]) -> None:
    """
    将新加载的配置文件值合并到已有配置中。

    后加载的文件值会覆盖先前的同名键。

    Args:
        target: 目标配置字典（会被就地修改）
        incoming: 新加载的配置值字典

    Example:
        >>> target = {"top": {}, "providers": {"anthropic": {}, "openai": {}}}
        >>> _merge_file_values(target, {"top": {"model": "gpt-4o"}, "providers": {...}})
    """
    target["top"].update(incoming.get("top", {}))
    for provider in ("anthropic", "openai"):
        target["providers"][provider].update(incoming.get("providers", {}).get(provider, {}))


def _provider_env_values(env_values: dict[str, Any], provider: str) -> dict[str, Any]:
    """
    根据选定的提供商从环境变量值中提取对应的 API 密钥和 URL。

    Args:
        env_values: 环境变量加载结果
        provider: 选定的提供商名称

    Returns:
        包含 "api_key" 和 "base_url" 的字典

    Example:
        >>> _provider_env_values({"openai_api_key": "sk-xxx"}, "openai")
        {"api_key": "sk-xxx", "base_url": None}
    """
    provider = validate_provider(provider)
    if provider == "openai":
        return {
            "api_key": env_values.get("openai_api_key"),
            "base_url": env_values.get("openai_base_url"),
        }
    return {
        "api_key": env_values.get("anthropic_api_key"),
        "base_url": env_values.get("anthropic_base_url"),
    }
