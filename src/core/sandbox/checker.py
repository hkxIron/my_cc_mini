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
    """
    bwrap 是 Bubblewrap 的命令行工具，一个轻量级的 Linux 沙箱容器工具。

    它通过 Linux 内核的用户命名空间（user namespaces）创建隔离环境，可以：

    限制文件系统访问：只暴露指定目录，其余不可见
    限制网络：禁止沙箱内进程访问网络
    限制进程可见性：隔离 PID 命名空间
    无需 root 权限：普通用户就能运行
    在 cc-mini 中的用途是：把 Bash 工具的命令执行放进沙箱，防止 LLM 生成的命令造成破坏（误删文件、访问敏感目录等）。

    类比：

    Docker → 重量级，需要 daemon
    bwrap → 极轻量，单条命令就能包裹，适合临时隔离单个进程
    典型用法：

    bwrap --ro-bind / / --dev /dev --tmpfs /tmp --unshare-net -- ls /home
        逐段解释：
        参数	含义
        --ro-bind / /	把宿主的 / 只读挂载到沙箱的 /（沙箱能看到所有文件，但不能修改）
        --dev /dev	在沙箱内创建一个基本的 /dev（提供 /dev/null、/dev/zero 等基础设备）
        --tmpfs /tmp	沙箱的 /tmp 是独立的内存文件系统（写入不影响宿主）
        --unshare-net	隔离网络命名空间（沙箱内无法访问网络）
        --	参数结束，后面是要执行的命令
        ls /home	在沙箱内执行的实际命令
        整体效果：在一个只读文件系统 + 无网络的隔离环境中执行 ls /home。命令能读取宿主文件，但不能写入任何东西，也不能联网。
    """
    try:
        proc: subprocess.CompletedProcess[bytes] = subprocess.run(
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
