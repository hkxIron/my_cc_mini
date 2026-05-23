"""Sandbox 子系统模块入口。

本模块为 cc-mini 提供基于 bubblewrap (bwrap) 的命令隔离沙箱功能，
用于在 BashTool 执行用户命令时提供安全隔离环境。

主要导出:
    - SandboxConfig / SandboxFilesystemConfig: 沙箱配置数据类
    - load_sandbox_config / save_sandbox_config: 配置的加载与持久化
    - DependencyCheck / check_dependencies: 系统依赖检测
    - contains_excluded_command: 命令排除匹配
    - build_bwrap_args / wrap_command: bwrap 命令构建
    - SandboxManager: 沙箱统一管理器
"""

from .config import SandboxConfig, SandboxFilesystemConfig, load_sandbox_config, save_sandbox_config
from .checker import DependencyCheck, check_dependencies
from .command_matcher import contains_excluded_command
from .wrapper import build_bwrap_args, wrap_command
from .manager import SandboxManager

__all__ = [
    "SandboxConfig",
    "SandboxFilesystemConfig",
    "load_sandbox_config",
    "save_sandbox_config",
    "DependencyCheck",
    "check_dependencies",
    "contains_excluded_command",
    "build_bwrap_args",
    "wrap_command",
    "SandboxManager",
]
