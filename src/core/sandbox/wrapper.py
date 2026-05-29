"""生成 bwrap 命令行，将用户命令包装在沙箱中执行。

本模块负责根据沙箱配置构建完整的 bubblewrap (bwrap) 命令参数列表，
实现文件系统隔离、网络隔离、进程隔离等安全特性。

bwrap 关键参数说明:
- --ro-bind src dest : 只读挂载
- --bind src dest    : 读写挂载
- --dev /dev         : 最小化 /dev 设备
- --proc /proc       : 挂载 /proc 文件系统
- --tmpfs /tmp       : 临时文件系统
- --unshare-net      : 隔离网络命名空间
- --die-with-parent  : 父进程退出时终止子进程
- -- /bin/sh -c CMD  : 在沙箱中执行命令

对应:
- sandbox-adapter.ts convertToSandboxRuntimeConfig (lines 172-381)
- sandbox-adapter.ts wrapWithSandbox (lines 704-725)
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path

from core.sandbox.config import SandboxFilesystemConfig

from .config import SandboxConfig

"""
Bubblewrap 是一个轻量级的 Linux 沙盒工具，由 Flatpak 项目开发，专注于为非特权用户提供安全的容器隔离能力。
它利用 Linux 内核的命名空间（namespaces）技术创建隔离的执行环境，但相比 Docker 等完整容器方案，Bubblewrap 的代码库极小、设计简洁、启动速度极快


这个代码构建了一个安全的命令执行沙箱，使用 bwrap (Bubblewrap) 来隔离和控制命令的访问权限。

真实文件系统                    沙箱视图
/ (全局)          →    / (只读)
/home/user/docs   →    /home/user/docs (可写，如果在allow_write中)
/etc/passwd       →    /etc/passwd (只读，即使在allow_write中)
/secret/data      →    /secret/data (空目录，不可见)


config = SandboxConfig(
    filesystem=FilesystemConfig(
        allow_write=["./output", "./temp"],      # 只允许写入这些目录
        deny_write=["./config", "./.env"],       # 强制只读敏感文件
        deny_read=["./secret", "./keys"],        # 完全隐藏机密文件
    ),
    unshare_net=True,  # 禁用网络
)

command = "python script.py --process-data"
bwrap_cmd = wrap_command(command, config, cwd="/home/user/project")

# 实际执行的命令：
# bwrap --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp \
#   --bind /home/user/project/output /home/user/project/output \
#   --ro-bind /home/user/project/.env /home/user/project/.env \
#   --tmpfs /home/user/project/secret \
#   --bind /home/user/project /home/user/project --chdir /home/user/project \
#   --unshare-net --die-with-parent --unshare-pid \
#   --ro-bind /home/user/project/.cc-mini.toml /home/user/project/.cc-mini.toml \
#   -- /bin/sh -c "python script.py --process-data"
#
# 参数解释：
# --ro-bind / /                  将宿主根目录只读挂载到沙箱（沙箱可读不可写）
# --dev /dev                     在沙箱内创建基本设备节点（/dev/null, /dev/zero 等）
# --proc /proc                   挂载 /proc 文件系统（进程信息，部分程序依赖）
# --tmpfs /tmp                   沙箱内的 /tmp 为独立内存文件系统（写入不影响宿主）
# --bind src dst                 可读写挂载（output 目录需要写入权限）
# --ro-bind src dst              只读挂载指定文件（如 .env 配置可读不可改）
# --tmpfs path                   用空的 tmpfs 覆盖敏感目录（如 secret，沙箱内不可见原内容）
# --chdir dir                    设置沙箱内的工作目录
# --unshare-net                  隔离网络命名空间（沙箱内无法访问网络）
# --die-with-parent              父进程退出时自动杀死沙箱进程（防止孤儿进程）
# --unshare-pid                  隔离 PID 命名空间（沙箱内看不到宿主其他进程）
# -- cmd                         分隔符后为沙箱内实际执行的命令


"""


def build_bwrap_args(
    command: str,
    config: SandboxConfig,
    cwd: str | None = None,
) -> list[str]:
    """根据配置构建完整的 bwrap 参数列表。

    返回的列表可直接传递给 subprocess.run() 执行。

    挂载顺序重要: bwrap 按参数顺序处理，后面的挂载会覆盖前面的。
    策略: --ro-bind / / 全局只读 -> --bind 授予写权限 -> --ro-bind 保护特定文件

    Args:
        command: 要在沙箱中执行的命令字符串
        config: 沙箱配置实例
        cwd: 工作目录路径，为 None 时使用当前目录

    Returns:
        完整的 bwrap 命令参数列表

    Example:
        >>> config = SandboxConfig(enabled=True, unshare_net=True)
        >>> args = build_bwrap_args("echo hello", config, cwd="/tmp")
        >>> args[0]
        'bwrap'
        >>> "--unshare-net" in args
        True
    """
    cwd = cwd or os.getcwd()
    args = ["bwrap"]

    # === 基础挂载 ===
    args.extend(["--ro-bind", "/", "/"])  # 全局只读挂载根文件系统
    args.extend(["--dev", "/dev"])  # 最小化 /dev 设备节点
    args.extend(["--proc", "/proc"])  # 挂载 /proc 文件系统
    args.extend(["--tmpfs", "/tmp"])  # 临时文件系统（隔离 /tmp）

    # === 可写目录 ===
    # 将 allow_write 中的路径以读写方式绑定挂载
    fs: SandboxFilesystemConfig = config.filesystem
    for write_path in _resolve_paths(fs.allow_write, cwd):
        if os.path.exists(write_path):
            args.extend(["--bind", write_path, write_path])

    # === 禁止写入（强制只读，即使在 allow_write 范围内）===
    # 对应 sandbox-adapter.ts:230-255
    for deny_path in _resolve_paths(fs.deny_write, cwd):
        if os.path.exists(deny_path):
            args.extend(["--ro-bind", deny_path, deny_path])

    # === 禁止读取（用空 tmpfs 遮盖，使内容不可见）===
    for deny_path in _resolve_paths(fs.deny_read, cwd):
        if os.path.exists(deny_path):
            args.extend(["--tmpfs", deny_path])

    # === 工作目录 ===
    # 确保工作目录可写并设置为沙箱内的当前目录
    args.extend(["--bind", cwd, cwd])
    args.extend(["--chdir", cwd])

    # === 网络隔离 ===
    if config.unshare_net:
        args.append("--unshare-net")

    # === 安全选项 ===
    args.append("--die-with-parent")  # 父进程退出时自动终止沙箱进程
    args.append("--unshare-pid")  # 隔离 PID 命名空间

    # === 配置文件保护 ===
    # 将关键配置文件设为只读，防止沙箱内命令篡改
    # 对应 sandbox-adapter.ts:230-236
    for protected in _get_protected_paths(cwd):
        if os.path.exists(protected):
            args.extend(["--ro-bind", protected, protected])

    # === 执行命令 ===
    # 使用 /bin/sh -c 执行用户命令，支持管道、重定向等 shell 特性
    args.extend(["--", "/bin/sh", "-c", command])

    return args


def wrap_command(
    command: str,
    config: SandboxConfig,
    cwd: str | None = None,
) -> str:
    """将命令包装为 bwrap 沙箱命令字符串。

    对应 wrapWithSandbox (sandbox-adapter.ts:704-725)。
    返回适用于 shell=True 执行的字符串。

    Args:
        command: 要在沙箱中执行的命令字符串
        config: 沙箱配置实例
        cwd: 工作目录路径，为 None 时使用当前目录

    Returns:
        经过 shell 转义的完整 bwrap 命令字符串

    Example:
        >>> config = SandboxConfig(enabled=True)
        >>> cmd = wrap_command("echo hello", config, cwd="/tmp")
        >>> cmd.startswith("bwrap")
        True
    """
    bwrap_args = build_bwrap_args(command, config, cwd)
    # 对每个参数进行 shell 转义，确保特殊字符安全
    return " ".join(shlex.quote(a) for a in bwrap_args)


def _resolve_paths(patterns: list[str], cwd: str) -> list[str]:
    """将路径模式解析为绝对路径列表。

    规则（对应 resolveSandboxFilesystemPath）:
    - "."  -> 当前工作目录 (cwd)
    - "~/" -> 用户主目录
    - "/" 开头 -> 绝对路径，直接使用
    - 其他 -> 相对于 cwd 的路径

    Args:
        patterns: 路径模式列表
        cwd: 当前工作目录的绝对路径

    Returns:
        解析后的绝对路径列表

    Example:
        >>> _resolve_paths([".", "~/docs", "/etc", "src"], "/home/user/project")
        ['/home/user/project', '/home/user/docs', '/etc', '/home/user/project/src']
    """
    resolved = []
    for p in patterns:
        if p == ".":
            # "." 代表当前工作目录
            resolved.append(cwd)
        elif p.startswith("~/"):
            # "~/" 开头展开为用户主目录
            resolved.append(str(Path.home() / p[2:]))
        elif p.startswith("/"):
            # 绝对路径直接使用
            resolved.append(p)
        else:
            # 相对路径基于 cwd 解析
            resolved.append(str(Path(cwd) / p))
    return resolved


def _get_protected_paths(cwd: str) -> list[str]:
    """获取沙箱内必须只读保护的路径列表。

    这些文件不应被沙箱内的命令修改，包括:
    - .cc-mini.toml (项目级配置)
    - ~/.config/cc-mini/config.toml (全局配置)
    - CLAUDE.md (不应被沙箱内命令修改)

    对应 sandbox-adapter.ts:230-255。

    Args:
        cwd: 当前工作目录的绝对路径

    Returns:
        需要只读保护的文件路径列表（仅包含实际存在的文件）

    Example:
        >>> paths = _get_protected_paths("/home/user/project")
        >>> # 返回实际存在的受保护文件路径
    """
    paths = []
    # 项目级配置文件
    local_config = Path(cwd) / ".cc-mini.toml"
    if local_config.exists():
        paths.append(str(local_config))
    # 全局配置文件
    global_config = Path.home() / ".config" / "cc-mini" / "config.toml"
    if global_config.exists():
        paths.append(str(global_config))
    # CLAUDE.md 文件
    claude_md = Path(cwd) / "CLAUDE.md"
    if claude_md.exists():
        paths.append(str(claude_md))
    return paths
