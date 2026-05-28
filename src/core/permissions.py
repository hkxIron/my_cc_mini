"""权限检查模块 — 控制工具执行的用户授权流程。

本模块实现了工具调用的权限管理系统：
- 只读工具自动放行
- 写入/执行类工具需要用户确认（y/n/a）
- 支持自动批准模式和沙箱模式
- 支持 ESC 键取消操作

对应 claude-code 的权限检查机制。
"""

from __future__ import annotations
import os
import sys
import select
from typing import Literal, TYPE_CHECKING

from core.sandbox.manager import SandboxManager
from .tools.base import Tool

if TYPE_CHECKING:
    from ._keylistener import EscListener
    from .sandbox.manager import SandboxManager

# 权限行为类型：允许或拒绝
PermissionBehavior = Literal["allow", "deny"]


class PermissionChecker:
    """工具调用权限检查器。

    只读工具自动放行；Bash/写入操作需要提示用户确认（y/n/always）。
    支持自动批准模式和沙箱自动放行机制。

    Args:
        auto_approve: 是否自动批准所有操作（跳过用户确认）
        sandbox_manager: 沙箱管理器（用于判断命令是否可在沙箱中安全执行）

    Example:
        >>> checker = PermissionChecker(auto_approve=False)
        >>> result = checker.check(bash_tool, {"command": "rm -rf /"})
        # 提示用户确认
    """

    def __init__(
        self,
        auto_approve: bool = False,
        sandbox_manager: SandboxManager | None = None,
    ):
        """初始化权限检查器。"""
        self._auto_approve = auto_approve
        self._always_allow: set[str] = set()  # 用户选择"always"后永久放行的工具集合
        self._esc_listener: EscListener | None = None
        self._sandbox: SandboxManager | None = sandbox_manager

    def set_esc_listener(self, listener: EscListener | None):
        """设置 ESC 键监听器引用，用于在权限提示时暂停/恢复监听。

        Args:
            listener: ESC 键监听器实例，None 表示移除

        Returns:
            None

        Example:
            >>> checker.set_esc_listener(esc_listener)
        """
        self._esc_listener = listener

    def check(self, tool: Tool, inputs: dict) -> PermissionBehavior:
        """检查工具调用是否被允许执行。

        按优先级依次检查：只读工具 > 自动批准 > 永久放行列表 > 沙箱放行 > 询问用户。

        Args:
            tool: 要执行的工具对象
            inputs: 工具输入参数字典

        Returns:
            "allow" 允许执行，"deny" 拒绝执行

        Example:
            >>> checker.check(read_tool, {"file_path": "/tmp/a.txt"})
            "allow"
        """
        # 只读工具直接放行
        if tool.is_read_only():
            return "allow"
        if self._auto_approve:
            return "allow"
        if tool.name in self._always_allow:
            return "allow"

        # 沙箱自动放行：沙箱中的 Bash 命令无需确认
        if (
            tool.name == "Bash"
            and self._sandbox is not None
            and self._sandbox.is_auto_allow()
            and self._sandbox.should_sandbox(inputs.get("command", ""))
        ):
            return "allow"

        return self._ask_user(tool, inputs)

    def _ask_user(self, tool: Tool, inputs: dict) -> PermissionBehavior:
        """向用户显示权限确认提示并等待输入。

        在 cbreak 模式下直接读取单个字符，无需按回车。
        支持 ESC 键直接拒绝并触发取消操作。

        Args:
            tool: 要执行的工具对象
            inputs: 工具输入参数字典

        Returns:
            "allow" 用户批准，"deny" 用户拒绝

        Example:
            >>> result = checker._prompt_user(bash_tool, {"command": "ls"})
            # 等待用户输入 y/n/a
        """
        from rich.console import Console
        console = Console()
        console.print(f"\n[bold yellow]Permission required:[/bold yellow] [bold]{tool.name}[/bold]")
        for k, v in inputs.items():
            val = str(v)[:200] + ("..." if len(str(v)) > 200 else "")
            console.print(f"  [dim]{k}:[/dim] {val}")

        console.print("\n  Allow? \\[y]es / \\[n]o / \\[a]lways: ", end="")

        # 暂停 ESC 监听器，避免它抢占键盘输入
        if self._esc_listener:
            self._esc_listener.pause()

        fd = sys.stdin.fileno()
        try:
            while True:
                # cbreak 模式下：直接读取单字节，无需按回车
                read_byte = os.read(fd, 1)

                # 检测 ESC 键 — 需要区分单独 ESC 和转义序列（方向键等以 \x1b 开头）
                if read_byte == b'\x1b':
                    if select.select([fd], [], [], 0.05)[0]:
                        # 转义序列 — 清空后续字节并忽略
                        while select.select([fd], [], [], 0.01)[0]:
                            os.read(fd, 64)
                        continue
                    # 真正的 ESC 按键
                    console.print()
                    if self._esc_listener:
                        self._esc_listener.pressed = True
                    return "deny"

                choice = read_byte.decode("utf-8", errors="ignore").lower()
                console.print(choice)  # 回显用户输入的字符

                if choice == 'y':
                    return "allow"
                if choice == 'n':
                    return "deny"
                if choice == 'a':
                    # 将此工具加入永久放行列表
                    self._always_allow.add(tool.name)
                    return "allow"
                console.print("  Please enter y, n, or a: ", end="")
        finally:
            # 恢复 ESC 监听器
            if self._esc_listener:
                self._esc_listener.resume()
