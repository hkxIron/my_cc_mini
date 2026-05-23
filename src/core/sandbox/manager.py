"""沙箱管理器：统一对外接口。

本模块提供 SandboxManager 类作为沙箱子系统的统一入口，
协调 config/checker/wrapper/command_matcher 各子模块完成沙箱的完整生命周期管理。

对应 sandbox-adapter.ts ISandboxManager interface (lines 880-922)。

典型用法:
    manager = SandboxManager()
    if manager.should_sandbox("ls -la"):
        wrapped = manager.wrap("ls -la")
"""

from __future__ import annotations

from pathlib import Path

from .config import SandboxConfig, load_sandbox_config, save_sandbox_config
from .checker import DependencyCheck, check_dependencies
from .command_matcher import contains_excluded_command
from .wrapper import wrap_command, build_bwrap_args


class SandboxManager:
    """沙箱管理器。

    统一管理沙箱的配置、依赖检查、命令判断与命令包装。
    生命周期: 在 main.py 中创建一次，贯穿整个 REPL 会话。

    Args:
        config: 可选的沙箱配置实例，为 None 时使用默认配置

    Example:
        >>> manager = SandboxManager(SandboxConfig(enabled=True))
        >>> manager.is_enabled()
        True
    """

    def __init__(self, config: SandboxConfig | None = None):
        self._config = config or SandboxConfig()
        # 依赖检查结果缓存，避免重复检测
        self._dep_check: DependencyCheck | None = None

    @property
    def config(self) -> SandboxConfig:
        """获取当前沙箱配置。

        Returns:
            当前生效的 SandboxConfig 实例

        Example:
            >>> manager = SandboxManager()
            >>> manager.config.enabled
            False
        """
        return self._config

    # === State queries ===

    def is_enabled(self) -> bool:
        """判断沙箱是否实际可用。

        需同时满足: 配置中启用 且 系统依赖检查通过。
        对应 isSandboxingEnabled (sandbox-adapter.ts:532-547)。

        Returns:
            沙箱是否可用

        Example:
            >>> manager = SandboxManager(SandboxConfig(enabled=True))
            >>> manager.is_enabled()  # 取决于系统是否有 bwrap
            True
        """
        if not self._config.enabled:
            return False
        return self.check_dependencies().ok

    def is_auto_allow(self) -> bool:
        """判断是否处于自动批准模式。

        当沙箱启用且 auto_allow_bash 为 True 时，bash 命令将自动批准执行。
        对应 isAutoAllowBashIfSandboxedEnabled()。

        Returns:
            是否为自动批准模式

        Example:
            >>> manager = SandboxManager(SandboxConfig(enabled=True, auto_allow_bash=True))
            >>> manager.is_auto_allow()
            True
        """
        return self._config.enabled and self._config.auto_allow_bash

    def check_dependencies(self) -> DependencyCheck:
        """检查系统依赖（每次会话缓存结果）。

        首次调用执行实际检查，后续调用返回缓存结果。
        对应原始代码中 memoized checkDependencies。

        Returns:
            DependencyCheck 实例，包含错误和警告信息

        Example:
            >>> manager = SandboxManager()
            >>> result = manager.check_dependencies()
            >>> result.ok
            True
        """
        if self._dep_check is None:
            self._dep_check = check_dependencies()
        return self._dep_check

    # === Command decisions ===

    def should_sandbox(
        self, command: str, dangerously_disable: bool = False
    ) -> bool:
        """判断某条命令是否应该在沙箱中执行。

        综合考虑: 沙箱是否启用、命令是否被排除、是否设置了强制禁用标志等。
        对应 shouldUseSandbox (shouldUseSandbox.ts:130-153)。

        Args:
            command: 待执行的命令字符串
            dangerously_disable: 是否通过 dangerouslyDisableSandbox 标志强制跳过沙箱

        Returns:
            True 表示该命令需要沙箱包装

        Example:
            >>> manager = SandboxManager(SandboxConfig(enabled=True))
            >>> manager.should_sandbox("ls -la")
            True
            >>> manager.should_sandbox("", dangerously_disable=False)
            False
        """
        # 沙箱未启用或依赖不满足时不使用沙箱
        if not self.is_enabled():
            return False
        # 用户显式禁用且配置允许回退时跳过沙箱
        if dangerously_disable and self._config.allow_unsandboxed:
            return False
        # 空命令不需要沙箱
        if not command:
            return False
        # 匹配排除模式的命令跳过沙箱
        if contains_excluded_command(command, self._config.excluded_commands):
            return False
        return True

    # === Command wrapping ===

    def wrap(self, command: str, cwd: str | None = None) -> str:
        """将命令包装为沙箱执行形式（返回字符串，适用于 shell=True）。

        对应 wrapWithSandbox (sandbox-adapter.ts:704-725)。

        Args:
            command: 原始命令字符串
            cwd: 工作目录路径，为 None 时使用当前目录

        Returns:
            包装后的完整 bwrap 命令字符串

        Example:
            >>> manager = SandboxManager(SandboxConfig(enabled=True))
            >>> wrapped = manager.wrap("echo hello", cwd="/tmp")
            >>> wrapped.startswith("bwrap")
            True
        """
        return wrap_command(command, self._config, cwd)

    def build_args(self, command: str, cwd: str | None = None) -> list[str]:
        """构建 bwrap 参数列表（适用于 shell=False 的 subprocess 调用）。

        Args:
            command: 原始命令字符串
            cwd: 工作目录路径，为 None 时使用当前目录

        Returns:
            bwrap 命令参数列表，可直接传给 subprocess.run()

        Example:
            >>> manager = SandboxManager(SandboxConfig(enabled=True))
            >>> args = manager.build_args("echo hello")
            >>> args[0]
            'bwrap'
        """
        return build_bwrap_args(command, self._config, cwd)

    # === Settings modification ===

    def set_mode(self, mode: str) -> str:
        """设置沙箱运行模式。

        对应 SandboxSettings.tsx handleSelect。

        Args:
            mode: 模式字符串，支持 "auto-allow" | "regular" | "disabled"

        Returns:
            描述模式变更结果的字符串

        Example:
            >>> manager = SandboxManager()
            >>> manager.set_mode("auto-allow")
            'Sandbox enabled with auto-allow for bash commands'
            >>> manager.config.enabled
            True
        """
        if mode == "auto-allow":
            self._config.enabled = True
            self._config.auto_allow_bash = True
            return "Sandbox enabled with auto-allow for bash commands"
        elif mode == "regular":
            self._config.enabled = True
            self._config.auto_allow_bash = False
            return "Sandbox enabled with regular bash permissions"
        elif mode == "disabled":
            self._config.enabled = False
            self._config.auto_allow_bash = False
            return "Sandbox disabled"
        else:
            return f"Unknown mode: {mode}"

    def add_excluded_command(self, pattern: str) -> str:
        """添加一个命令排除模式。

        已存在相同模式时不会重复添加。
        对应 /sandbox exclude 子命令。

        Args:
            pattern: 命令排除模式（支持精确匹配、前缀匹配、通配符匹配）

        Returns:
            操作结果描述字符串

        Example:
            >>> manager = SandboxManager()
            >>> manager.add_excluded_command("npm run *")
            'Added excluded pattern: npm run *'
        """
        # 去重: 避免重复添加相同模式
        if pattern not in self._config.excluded_commands:
            self._config.excluded_commands.append(pattern)
        return f"Added excluded pattern: {pattern}"

    def save(self, path: Path | None = None) -> None:
        """将当前配置持久化到 TOML 文件。

        Args:
            path: 目标文件路径，为 None 时保存到当前目录的 .cc-mini.toml

        Returns:
            None

        Example:
            >>> manager = SandboxManager(SandboxConfig(enabled=True))
            >>> manager.save(Path("/tmp/.cc-mini.toml"))
        """
        target = path or (Path.cwd() / ".cc-mini.toml")
        save_sandbox_config(self._config, target)
