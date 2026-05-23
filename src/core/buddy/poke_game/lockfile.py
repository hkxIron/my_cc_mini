"""Cross-terminal single-instance lock for Idle Adventure.

Only one IA session can run at a time across all terminals.
Uses PID + heartbeat to detect stale locks.

本模块实现跨终端的单实例锁机制，确保同一时间只有一个游戏实例在运行：
- 基于文件锁 + PID + 心跳时间戳的三重验证
- 自动检测和清理过期的僵尸锁（进程已死或心跳超时）
- 支持心跳更新以保持锁的活跃状态
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

# 锁文件路径和超时配置
_CONFIG_DIR = Path.home() / ".config" / "mini-claude"
_LOCK_FILE = _CONFIG_DIR / "ia_game.lock"
_HEARTBEAT_INTERVAL = 30  # seconds（心跳更新间隔）
_HEARTBEAT_TIMEOUT = 60   # seconds — stale if older（心跳超时阈值，超过则视为过期锁）


def _pid_alive(pid: int) -> bool:
    """
    检查指定 PID 的进程是否仍在运行。

    使用 os.kill(pid, 0) 探测进程存活状态（不会真正发送信号）。

    Args:
        pid: 要检查的进程 ID

    Returns:
        进程存活返回 True；不存在或无权访问返回 False

    Example:
        >>> _pid_alive(os.getpid())
        True
        >>> _pid_alive(99999999)
        False
    """
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def acquire_lock() -> bool:
    """
    尝试获取游戏锁。

    获取逻辑：
    1. 若锁文件不存在，直接创建并获取
    2. 若锁文件存在，检查持有者进程是否存活且心跳未超时
    3. 若持有者已死或心跳过期，覆盖旧锁文件

    Returns:
        成功获取返回 True；另一个活跃会话存在时返回 False

    Example:
        >>> if acquire_lock():
        ...     print("游戏锁获取成功")
    """
    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)

    if _LOCK_FILE.exists():
        try:
            data = json.loads(_LOCK_FILE.read_text(encoding="utf-8"))
            pid = data.get("pid", -1)
            heartbeat = data.get("heartbeat", 0)
            # Check if the owning process is still alive AND heartbeat is fresh
            # 检查锁持有者进程是否存活且心跳未超时
            if _pid_alive(pid) and (time.time() - heartbeat) < _HEARTBEAT_TIMEOUT:
                return False  # Another active session（另一个活跃会话存在）
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            pass  # Corrupted lock file — safe to overwrite（损坏的锁文件可以安全覆盖）

    # Write new lock（写入新锁）
    lock_data = {
        "pid": os.getpid(),
        "started_at": time.time(),
        "heartbeat": time.time(),
    }
    try:
        _LOCK_FILE.write_text(json.dumps(lock_data), encoding="utf-8")
    except OSError:
        return False
    return True


def release_lock() -> None:
    """
    释放游戏锁。

    仅当锁文件中的 PID 与当前进程匹配时才删除，防止误删其他进程的锁。

    Example:
        >>> release_lock()
    """
    try:
        if _LOCK_FILE.exists():
            # Only delete if we own it（仅删除自己持有的锁）
            data = json.loads(_LOCK_FILE.read_text(encoding="utf-8"))
            if data.get("pid") == os.getpid():
                _LOCK_FILE.unlink(missing_ok=True)
    except (json.JSONDecodeError, OSError):
        # Best effort（尽力清理）
        try:
            _LOCK_FILE.unlink(missing_ok=True)
        except OSError:
            pass


def update_heartbeat() -> None:
    """
    更新锁文件中的心跳时间戳。

    由心跳线程每 30 秒调用一次，维持锁的活跃状态。
    仅当锁文件中的 PID 与当前进程匹配时才更新。

    Example:
        >>> update_heartbeat()
    """
    try:
        if not _LOCK_FILE.exists():
            return
        data = json.loads(_LOCK_FILE.read_text(encoding="utf-8"))
        if data.get("pid") == os.getpid():
            data["heartbeat"] = time.time()
            _LOCK_FILE.write_text(json.dumps(data), encoding="utf-8")
    except (json.JSONDecodeError, OSError):
        pass
