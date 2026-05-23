"""系统依赖检测模块：检测沙箱运行所需的系统依赖项。

本模块检查运行 bubblewrap 沙箱所需的系统环境条件，包括:
- 操作系统平台（仅支持 Linux）
- bwrap 可执行文件是否存在
- 用户命名空间是否可用
- bwrap 运行时测试

对应 sandbox-adapter.ts checkDependencies() (lines 451-457)
和 SandboxDependenciesTab.tsx 的展示逻辑。
"""

from __future__ import annotations

import platform
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class DependencyCheck:
    """依赖检查结果数据类。

    存储沙箱依赖检查的结果，包含致命错误和非致命警告。
    对应 SandboxDependencyCheck 类型。

    Args:
        errors: 致命错误列表（存在任何错误则沙箱无法运行）
        warnings: 非致命警告列表（可降级运行）

    Example:
        >>> result = DependencyCheck()
        >>> result.ok
        True
        >>> result.errors.append("bwrap not found")
        >>> result.ok
        False
    """

    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """判断依赖检查是否通过（无致命错误）。

        Returns:
            True 表示无错误，沙箱可以正常运行

        Example:
            >>> DependencyCheck().ok
            True
            >>> DependencyCheck(errors=["some error"]).ok
            False
        """
        return len(self.errors) == 0


def check_dependencies() -> DependencyCheck:
    """检查沙箱依赖项是否满足。

    按顺序检查以下条件（任一致命条件不满足即提前返回）:
    1. 平台检查 - 仅支持 Linux
    2. bwrap (bubblewrap) 二进制文件 - 必须存在
    3. 用户命名空间支持 - 某些内核/容器可能禁用
    4. bwrap 运行时测试 - 实际执行一次确认可用

    Returns:
        DependencyCheck 实例，包含检测到的错误和警告

    Example:
        >>> result = check_dependencies()
        >>> if result.ok:
        ...     print("沙箱依赖满足")
        ... else:
        ...     print(f"错误: {result.errors}")
    """
    result = DependencyCheck()

    # 0. 平台检查：沙箱仅在 Linux 上可用
    if platform.system() != "Linux":
        result.errors.append(
            f"Sandbox requires Linux (current: {platform.system()})"
        )
        return result

    # 1. 检查 bwrap 二进制文件是否在 PATH 中
    if not shutil.which("bwrap"):
        result.errors.append(
            "bubblewrap (bwrap) not found. Install: apt install bubblewrap"
        )
        return result

    # 2. 检查用户命名空间支持
    # 该文件不存在时表示内核默认允许，值为 "0" 时表示禁用
    userns_path = Path("/proc/sys/kernel/unprivileged_userns_clone")
    try:
        val = userns_path.read_text().strip()
        if val == "0":
            result.errors.append(
                "User namespaces disabled (unprivileged_userns_clone=0). "
                "Sandbox requires user namespace support."
            )
            return result
    except OSError:
        pass  # File not found means kernel allows by default

    # 3. 实际运行 bwrap 进行验证测试
    # 执行最简命令 /bin/true 确保 bwrap 能正常工作
    try:
        proc = subprocess.run(
            ["bwrap", "--ro-bind", "/", "/", "--", "/bin/true"],
            capture_output=True,
            timeout=5,
        )
        if proc.returncode != 0:
            stderr = proc.stderr.decode(errors="replace").strip()
            result.errors.append(f"bwrap test failed: {stderr}")
    except subprocess.TimeoutExpired:
        result.errors.append("bwrap test timed out")
    except (FileNotFoundError, OSError) as e:
        result.errors.append(f"bwrap test failed: {e}")

    return result
