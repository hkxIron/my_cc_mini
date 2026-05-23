"""命令排除匹配逻辑模块。

本模块实现沙箱命令排除规则的解析与匹配，用于判断某条命令是否应跳过沙箱。
支持三种匹配模式：精确匹配、前缀匹配和通配符匹配。

对应 shouldUseSandbox.ts containsExcludedCommand() (lines 21-128)。

典型用法:
    >>> contains_excluded_command("npm run build", ["npm run *"])
    True
    >>> contains_excluded_command("ls -la", ["git"])
    False
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from enum import Enum


class RuleType(Enum):
    """匹配规则类型枚举。

    定义三种命令匹配策略:
    - PREFIX: 前缀匹配（如 "npm run" 匹配 "npm run build"）
    - EXACT: 精确匹配（如 "git" 仅匹配 "git"）
    - WILDCARD: 通配符匹配（如 "npm run *" 匹配 "npm run anything"）
    """
    PREFIX = "prefix"
    EXACT = "exact"
    WILDCARD = "wildcard"


@dataclass
class MatchRule:
    """匹配规则数据类。

    Args:
        type: 规则类型（PREFIX/EXACT/WILDCARD）
        pattern: 匹配模式字符串

    Example:
        >>> rule = MatchRule(RuleType.EXACT, "git")
    """
    type: RuleType
    pattern: str


def parse_rule(pattern: str) -> MatchRule:
    """将排除模式字符串解析为 MatchRule 实例。

    规则判定逻辑（对应 bashPermissionRule）:
    - 包含 '*' 或 '?' -> 通配符匹配
    - 包含空格 -> 前缀匹配（"npm run" 匹配 "npm run xxx"）
    - 其他 -> 精确匹配（"git" 仅匹配 "git"）

    Args:
        pattern: 排除模式字符串

    Returns:
        解析后的 MatchRule 实例

    Example:
        >>> parse_rule("npm run *")
        MatchRule(type=<RuleType.WILDCARD: 'wildcard'>, pattern='npm run *')
        >>> parse_rule("npm run")
        MatchRule(type=<RuleType.PREFIX: 'prefix'>, pattern='npm run')
        >>> parse_rule("git")
        MatchRule(type=<RuleType.EXACT: 'exact'>, pattern='git')
    """
    stripped = pattern.strip()
    # 含通配符字符则为通配符匹配
    if "*" in stripped or "?" in stripped:
        return MatchRule(RuleType.WILDCARD, stripped)
    # 含空格则为前缀匹配（如 "npm run" 匹配 "npm run build"）
    if " " in stripped:
        return MatchRule(RuleType.PREFIX, stripped)
    # 默认为精确匹配
    return MatchRule(RuleType.EXACT, stripped)


def matches_rule(rule: MatchRule, command: str) -> bool:
    """检查命令是否匹配指定规则。

    Args:
        rule: 匹配规则
        command: 待检查的命令字符串

    Returns:
        True 表示命令匹配该规则

    Example:
        >>> rule = MatchRule(RuleType.PREFIX, "npm run")
        >>> matches_rule(rule, "npm run build")
        True
        >>> matches_rule(rule, "npm install")
        False
    """
    if rule.type == RuleType.EXACT:
        # 精确匹配：命令必须完全等于模式
        return command == rule.pattern
    if rule.type == RuleType.PREFIX:
        # 前缀匹配：命令等于模式 或 命令以"模式 + 空格"开头
        return command == rule.pattern or command.startswith(rule.pattern + " ")
    if rule.type == RuleType.WILDCARD:
        # 通配符匹配：使用 fnmatch 进行 shell 风格的模式匹配
        return fnmatch.fnmatch(command, rule.pattern)
    return False


def _split_compound_command(command: str) -> list[str]:
    """按 '&&' 分割复合命令。

    对应 splitCommand_DEPRECATED()。
    简单分割 - 不处理引号内的 '&&'。

    Args:
        command: 可能包含 '&&' 的复合命令字符串

    Returns:
        分割后的子命令列表（已去除首尾空白）

    Example:
        >>> _split_compound_command("cd /tmp && ls -la && echo done")
        ['cd /tmp', 'ls -la', 'echo done']
        >>> _split_compound_command("single command")
        ['single command']
    """
    return [part.strip() for part in command.split("&&") if part.strip()]


def _strip_env_prefix(command: str) -> str:
    """去除命令前导的环境变量赋值部分。

    例如 "FOO=bar BAZ=1 npm test" -> "npm test"
    对应 shouldUseSandbox.ts 中的环境变量剥离逻辑。

    Args:
        command: 可能带有前导环境变量赋值的命令字符串

    Returns:
        去除环境变量赋值后的命令字符串

    Example:
        >>> _strip_env_prefix("FOO=bar npm test")
        'npm test'
        >>> _strip_env_prefix("NODE_ENV=prod DEBUG=1 node app.js")
        'node app.js'
        >>> _strip_env_prefix("ls -la")
        'ls -la'
    """
    parts = command.split()
    i = 0
    # 跳过所有 KEY=VALUE 格式的前导部分
    while i < len(parts) and "=" in parts[i]:
        i += 1
    return " ".join(parts[i:]) if i < len(parts) else command


def contains_excluded_command(
    command: str,
    excluded_patterns: list[str],
) -> bool:
    """判断命令是否应被排除在沙箱之外。

    对应 containsExcludedCommand (shouldUseSandbox.ts:21-128)。
    处理逻辑:
    1. 按 '&&' 分割为子命令
    2. 对每个子命令，尝试去除环境变量前缀
    3. 对每个排除模式进行匹配
    4. 任意子命令匹配任意模式 -> 返回 True

    Args:
        command: 待检查的命令字符串（可能是复合命令）
        excluded_patterns: 排除模式列表

    Returns:
        True 表示命令应跳过沙箱

    Example:
        >>> contains_excluded_command("npm run build", ["npm run *"])
        True
        >>> contains_excluded_command("cd /tmp && npm test", ["npm *"])
        True
        >>> contains_excluded_command("ls -la", ["git", "npm *"])
        False
    """
    # 无排除模式时直接返回 False
    if not excluded_patterns:
        return False

    # 预解析所有排除模式为规则对象
    rules = [parse_rule(p) for p in excluded_patterns]
    # 分割复合命令
    subcommands = _split_compound_command(command)

    for subcmd in subcommands:
        # 对每个子命令生成候选列表：原始命令 + 去除环境变量后的命令
        candidates = [subcmd, _strip_env_prefix(subcmd)]
        candidates = list(dict.fromkeys(candidates))  # 去重并保持顺序

        for rule in rules:
            for cand in candidates:
                if matches_rule(rule, cand):
                    return True
    return False
