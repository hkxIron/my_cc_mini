"""
Bash 命令执行工具模块。

提供 BashTool 类，用于在子进程中执行 bash 命令并返回输出结果。
支持沙箱模式执行以增强安全性，以及自定义超时时间。
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from .base import Tool, ToolResult

if TYPE_CHECKING:
    from ..sandbox.manager import SandboxManager

# 默认命令执行超时时间（秒）
_DEFAULT_TIMEOUT = 120


class BashTool(Tool):
    """
    Bash 命令执行工具。

    在子进程中执行 bash 命令，返回 stdout 和 stderr 的组合输出。
    支持可选的沙箱执行模式和自定义超时时间。

    Example:
        >>> tool = BashTool(sandbox_manager=None)
        >>> result = tool.execute(command="echo hello")
        >>> result.content
        'hello'
    """

    name = "Bash"
    description = (
        "Execute a bash command. Returns stdout + stderr. "
        "Timeout defaults to 120s. Avoid interactive commands."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "The bash command to execute"},
            "timeout": {"type": "integer", "description": "Timeout in seconds", "default": 120},
            "dangerously_disable_sandbox": {
                "type": "boolean",
                "description": "If true and allowed by config, run outside sandbox",
            },
        },
        "required": ["command"],
    }

    def __init__(self, sandbox_manager: SandboxManager | None = None):
        """
        初始化 BashTool。

        Args:
            sandbox_manager: 沙箱管理器实例，为 None 时所有命令直接执行（无沙箱保护）
        """
        self._sandbox = sandbox_manager

    def execute(
        self,
        command: str,
        timeout: int = _DEFAULT_TIMEOUT,
        dangerously_disable_sandbox: bool = False,
    ) -> ToolResult:
        """
        执行一条 bash 命令。

        Args:
            command: 要执行的 bash 命令字符串
            timeout: 命令超时时间（秒），默认 120 秒
            dangerously_disable_sandbox: 若为 True 且配置允许，则绕过沙箱执行

        Returns:
            ToolResult，content 包含命令的 stdout、stderr 及退出码信息

        Example:
            >>> result = tool.execute(command="ls -la", timeout=30)
            >>> print(result.content)
            'total 8\\n...'
        """
        # Sandbox decision
        # 根据沙箱管理器决定是否在沙箱中执行命令
        use_sandbox = (
            self._sandbox is not None
            and self._sandbox.should_sandbox(command, dangerously_disable_sandbox)
        )

        # 如果需要沙箱，则用沙箱管理器包装命令
        actual_command = self._sandbox.wrap(command) if use_sandbox else command

        try:
            result = subprocess.run(
                actual_command, shell=True, capture_output=True, text=True, timeout=timeout
            )
            parts = []
            if result.stdout:
                parts.append(result.stdout.rstrip())
            if result.stderr:
                parts.append(f"[stderr]\n{result.stderr.rstrip()}")
            # 非零退出码表示命令执行失败，附加退出码信息
            if result.returncode != 0:
                parts.append(f"[exit code: {result.returncode}]")
            return ToolResult(content="\n".join(parts) if parts else "(no output)")
        except subprocess.TimeoutExpired:
            return ToolResult(content=f"Error: Command timed out after {timeout}s", is_error=True)
        except Exception as e:
            return ToolResult(content=f"Error: {e}", is_error=True)
