"""Token 用量与费用跟踪模块。

本模块实现 API 调用的 token 计数和费用计算功能，
支持多模型定价、缓存读写计费以及格式化的费用摘要输出。

Ported from claude-code-main's ``src/utils/modelCost.ts`` and
``src/cost-tracker.ts``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field


# ---------------------------------------------------------------------------
# Pricing per million tokens ($/MTok)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _PricingTier:
    """模型定价层级，定义每百万 token 的美元价格。

    Args:
        input: 输入 token 价格（$/MTok）
        output: 输出 token 价格（$/MTok）
        cache_write: 缓存写入 token 价格（$/MTok）
        cache_read: 缓存读取 token 价格（$/MTok）

    Example:
        >>> tier = _PricingTier(input=3.0, output=15.0, cache_write=3.75, cache_read=0.30)
    """
    input: float
    output: float
    cache_write: float
    cache_read: float


# 命名定价层级，对应 claude-code-main 中 modelCost.ts 的定义
_TIER_3_15 = _PricingTier(input=3.0, output=15.0, cache_write=3.75, cache_read=0.30)
_TIER_15_75 = _PricingTier(input=15.0, output=75.0, cache_write=18.75, cache_read=1.50)
_TIER_5_25 = _PricingTier(input=5.0, output=25.0, cache_write=6.25, cache_read=0.50)
_TIER_HAIKU_35 = _PricingTier(input=0.80, output=4.0, cache_write=1.0, cache_read=0.08)
_TIER_HAIKU_45 = _PricingTier(input=1.0, output=5.0, cache_write=1.25, cache_read=0.10)

# 模型前缀/子串 -> 定价层级。顺序重要：第一个匹配生效
_MODEL_PRICING: list[tuple[str, _PricingTier]] = [
    ("claude-3-5-haiku", _TIER_HAIKU_35),
    ("claude-haiku-4-5", _TIER_HAIKU_45),
    ("claude-opus-4-6", _TIER_5_25),
    ("claude-opus-4-5", _TIER_5_25),
    ("claude-opus-4-1", _TIER_15_75),
    ("claude-opus-4", _TIER_15_75),
    ("claude-sonnet", _TIER_3_15),
    ("claude-3-5-sonnet", _TIER_3_15),
    ("claude-3-7-sonnet", _TIER_3_15),
]

# 对于 Claude 系列的未知/旧版模型名称，使用默认层级
_DEFAULT_TIER = _TIER_3_15


def _tier_for_model(model: str) -> _PricingTier | None:
    """根据模型名称查找对应的定价层级。

    Args:
        model: 模型名称字符串

    Returns:
        匹配的定价层级，对于非 Claude 模型（如 GPT）返回 None

    Example:
        >>> _tier_for_model("claude-sonnet-4-6")
        _PricingTier(input=3.0, output=15.0, ...)
        >>> _tier_for_model("gpt-4o")
        None
    """
    model_lower = model.lower()
    for prefix, tier in _MODEL_PRICING:
        if prefix in model_lower:
            return tier
    # 非 Claude 系列模型（GPT、o1 等）返回 None 表示无法定价
    if model_lower.startswith(("gpt-", "o1", "o3", "o4")):
        return None
    return _DEFAULT_TIER


# ---------------------------------------------------------------------------
# Usage data
# ---------------------------------------------------------------------------

@dataclass
class ModelUsage:
    """单个模型的累计使用量统计。

    Args:
        input_tokens: 累计输入 token 数
        output_tokens: 累计输出 token 数
        cache_read_input_tokens: 累计缓存读取 token 数
        cache_creation_input_tokens: 累计缓存创建 token 数
        cost_usd: 累计费用（美元）
        api_duration_s: 累计 API 调用耗时（秒）
        pricing_known: 定价是否已知

    Example:
        >>> usage = ModelUsage(input_tokens=1000, output_tokens=500)
    """
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cost_usd: float = 0.0
    api_duration_s: float = 0.0
    pricing_known: bool = True


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------

def _fmt_tokens(n: int) -> str:
    """将 token 数量格式化为带 k/m 后缀的简写形式。

    与官方 CLI 的格式保持一致。

    Args:
        n: token 数量

    Returns:
        格式化后的字符串

    Example:
        >>> _fmt_tokens(1500)
        "1.5k"
        >>> _fmt_tokens(2000000)
        "2m"
    """
    if n >= 1_000_000:
        v = n / 1_000_000
        return f"{v:.1f}m" if v != int(v) else f"{int(v)}m"
    if n >= 1_000:
        v = n / 1_000
        return f"{v:.1f}k" if v != int(v) else f"{int(v)}k"
    return str(n)


def _fmt_duration(seconds: float) -> str:
    """将秒数格式化为人类可读的时间字符串。

    Args:
        seconds: 秒数

    Returns:
        格式化的时间字符串，如 'Xh Ym Zs'、'Ym Zs' 或 'Xs'

    Example:
        >>> _fmt_duration(3661)
        "1h 1m 1s"
        >>> _fmt_duration(90)
        "1m 30s"
    """
    if seconds < 0:
        seconds = 0
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    if h > 0:
        return f"{h}h {m}m {s}s"
    if m > 0:
        return f"{m}m {s}s"
    return f"{s}s"


# ---------------------------------------------------------------------------
# CostTracker
# ---------------------------------------------------------------------------

class CostTracker:
    """API 调用 token 用量和费用的累计跟踪器。

    在整个会话期间累计所有 API 调用的 token 使用量和费用，
    支持按模型分类统计，并提供格式化的摘要输出。

    Example:
        >>> tracker = CostTracker()
        >>> tracker.add_usage("claude-sonnet-4-6", {"input_tokens": 100, "output_tokens": 50})
        0.0009
        >>> print(tracker.format_cost())
    """

    def __init__(self) -> None:
        """初始化费用跟踪器，记录会话开始的墙钟时间。"""
        self._total_cost_usd: float = 0.0
        self._total_api_duration_s: float = 0.0
        self._model_usage: dict[str, ModelUsage] = {}
        self._wall_start: float = time.monotonic()  # 会话开始时间戳
        # 代码变更行数统计（仅 Edit/Write 工具调用时更新）
        self._lines_added: int = 0
        self._lines_removed: int = 0
        self._last_input_tokens: int = 0

    @property
    def total_cost_usd(self) -> float:
        """获取累计总费用（美元）。"""
        return self._total_cost_usd

    @property
    def last_input_tokens(self) -> int:
        """获取最近一次 API 调用的输入 token 数（反映当前上下文大小）。"""
        return self._last_input_tokens

    @staticmethod
    def calculate_cost(model: str, usage: dict) -> float:
        """计算单次 API 调用的费用。

        根据模型定价层级和 token 使用情况计算费用，
        缓存 token 按缓存费率计费而非常规输入费率。

        Args:
            model: 模型名称
            usage: 包含 token 计数的字典

        Returns:
            本次调用的费用（美元）

        Example:
            >>> CostTracker.calculate_cost("claude-sonnet-4-6",
            ...     {"input_tokens": 1000, "output_tokens": 500})
            0.0105
        """
        tier = _tier_for_model(model)
        if tier is None:
            return 0.0
        inp = usage.get("input_tokens", 0)
        out = usage.get("output_tokens", 0)
        cache_read = usage.get("cache_read_input_tokens", 0)
        cache_write = usage.get("cache_creation_input_tokens", 0)

        # 缓存 token 按缓存费率计费，常规输入 = 总输入 - 缓存读取 - 缓存写入
        regular_input = max(inp - cache_read - cache_write, 0)

        cost = (
            regular_input * tier.input
            + out * tier.output
            + cache_read * tier.cache_read
            + cache_write * tier.cache_write
        ) / 1_000_000  # 除以 100 万，因为定价单位是每百万 token
        return cost

    def add_usage(self, model: str, usage: dict, api_duration_s: float = 0.0) -> float:
        """记录一次 API 调用的 token 用量并返回该次调用的费用。

        Args:
            model: 模型名称
            usage: 包含 token 计数的字典
            api_duration_s: 本次 API 调用的耗时（秒）

        Returns:
            本次调用的费用（美元）

        Example:
            >>> tracker = CostTracker()
            >>> cost = tracker.add_usage("claude-sonnet-4-6",
            ...     {"input_tokens": 1000, "output_tokens": 500}, api_duration_s=1.5)
        """
        cost = self.calculate_cost(model, usage)
        self._total_cost_usd += cost
        self._total_api_duration_s += api_duration_s
        self._last_input_tokens = usage.get("input_tokens", 0)

        # 按模型累计使用量
        mu = self._model_usage.setdefault(model, ModelUsage())
        mu.input_tokens += usage.get("input_tokens", 0)
        mu.output_tokens += usage.get("output_tokens", 0)
        mu.cache_read_input_tokens += usage.get("cache_read_input_tokens", 0)
        mu.cache_creation_input_tokens += usage.get("cache_creation_input_tokens", 0)
        mu.cost_usd += cost
        mu.api_duration_s += api_duration_s
        if _tier_for_model(model) is None:
            mu.pricing_known = False
        return cost

    def add_lines_changed(self, added: int, removed: int) -> None:
        """记录代码变更行数（来自 Edit/Write 工具）。

        Args:
            added: 新增行数
            removed: 删除行数

        Returns:
            None

        Example:
            >>> tracker.add_lines_changed(added=10, removed=3)
        """
        self._lines_added += added
        self._lines_removed += removed

    def format_cost(self) -> str:
        """生成人类可读的费用摘要，匹配官方 Claude Code 的输出格式。

        包含总费用、API 耗时、墙钟时间、代码变更量以及按模型分类的详细用量。

        Returns:
            多行格式化的费用摘要字符串

        Example:
            >>> print(tracker.format_cost())
            Total cost:            $0.05
            Total duration (API):  1m 30s
            ...
        """
        if not self._model_usage:
            return "No API usage recorded."

        wall_s = time.monotonic() - self._wall_start
        unknown_pricing = any(not mu.pricing_known for mu in self._model_usage.values())
        lines: list[str] = []
        lines.append(f"Total cost:            ${self._total_cost_usd:.2f}")
        if unknown_pricing:
            lines.append("Pricing note:          Some model pricing is unavailable; total excludes those calls")
        lines.append(f"Total duration (API):  {_fmt_duration(self._total_api_duration_s)}")
        lines.append(f"Total duration (wall): {_fmt_duration(wall_s)}")
        la = self._lines_added
        lr = self._lines_removed
        lines.append(
            f"Total code changes:    {la} {'line' if la == 1 else 'lines'} added, "
            f"{lr} {'line' if lr == 1 else 'lines'} removed"
        )

        # 按模型输出使用量 — 每个模型一行紧凑格式
        lines.append("Usage by model:")

        # 右对齐模型名称
        max_name = max(len(m) for m in self._model_usage)
        for model, mu in sorted(self._model_usage.items()):
            parts: list[str] = []
            parts.append(f"{_fmt_tokens(mu.input_tokens)} input")
            parts.append(f"{_fmt_tokens(mu.output_tokens)} output")
            if mu.cache_read_input_tokens:
                parts.append(f"{_fmt_tokens(mu.cache_read_input_tokens)} cache read")
            if mu.cache_creation_input_tokens:
                parts.append(f"{_fmt_tokens(mu.cache_creation_input_tokens)} cache write")
            detail = ", ".join(parts)
            if not mu.pricing_known:
                detail += ", pricing unavailable"
            name_pad = model.rjust(max_name)
            lines.append(f"  {name_pad}:  {detail} (${mu.cost_usd:.4f})")

        return "\n".join(lines)
