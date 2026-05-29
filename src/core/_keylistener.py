"""后台 ESC 键监听器 — 在原始终端模式下监听 Escape 键。

本模块实现了一个后台守护线程，用于检测用户按下 ESC 键以中断当前操作。
对应 claude-code-main 的 AbortController 模式：当检测到 ESC 时，
监听器调用 on_cancel 回调，可以立即中断活动的 HTTP 流，
而不必等待下一个 yield 点。

使用 os.read()（无缓冲）而非 sys.stdin.read()，以避免
Python I/O 缓冲区与 select()（基于原始文件描述符）之间的不一致。

Matches claude-code-main's AbortController pattern: when ESC is detected,
the listener calls an on_cancel callback that can abort the active HTTP
stream immediately, rather than waiting for the next yield point.

Uses os.read() (unbuffered) instead of sys.stdin.read() to avoid
mismatches between Python's I/O buffer and select(), which operates
on the raw file descriptor.
"""
from __future__ import annotations

import os
import sys
import select
import threading
from typing import Callable

try:
    import termios
    import tty
    _HAS_TERMIOS = True
except ImportError:
    _HAS_TERMIOS = False


class EscListener:
    """ESC 键监听器上下文管理器，在守护线程中监听 ESC 按键。

    活动期间终端处于 cbreak 模式。调用 ``pause()`` 暂停监听
    （用于权限提示等交互输入），调用 ``resume()`` 恢复监听。

    cbreak 模式是终端的一种输入模式，介于"正常模式"和"raw 模式"之间：
    模式	行为
    正常模式（canonical）	用户按回车后才把整行输入交给程序
    cbreak 模式	每按一个键立即交给程序，但 Ctrl+C 等信号键仍然有效
    raw 模式	每个键立即交给程序，Ctrl+C 也不例外（程序必须自己处理）
    在这个键盘监听器的场景下用 cbreak 是因为：需要逐键响应（比如按 Esc 立即取消），同时又保留 Ctrl+C 能正常中断程序的安全机制。

    Args:
        on_cancel: ESC 被按下时调用的回调函数

    Example:
        >>> def cancel():
        ...     engine.cancel_turn()
        >>> listener = EscListener(on_cancel=cancel)
        >>> with listener:
        ...     for event in engine.submit(user_input):
        ...         if listener.pressed:
        ...             break
        ...         ...
    """

    def __init__(self, on_cancel_fn: Callable[[], None] | None = None):
        """初始化 ESC 监听器。

        Args:
            on_cancel: ESC 按下时的回调（None 则仅设置 pressed 标志）

        Example:
            >>> listener = EscListener(on_cancel=lambda: print("cancelled"))
        """
        self.pressed = False
        self._on_cancel = on_cancel_fn
        self._stop = threading.Event()  # 停止信号
        self._paused = threading.Event()   # set = 暂停, clear = 运行
        self._thread: threading.Thread | None = None
        self._old_settings = None  # 保存的终端原始设置
        self._fd = sys.stdin.fileno()

    # -- context manager --------------------------------------------------

    def __enter__(self):
        """进入上下文：保存终端设置、切换到 cbreak 模式、启动监听线程。

        Returns:
            self

        Example:
            >>> with EscListener() as listener:
            ...     pass
        """
        self.pressed = False
        self._stop.clear()
        self._paused.clear()
        # 保存终端设置并切换到 cbreak 模式
        # (字符立即可用，Ctrl+C 仍然触发 KeyboardInterrupt)
        self._old_settings = termios.tcgetattr(self._fd)
        tty.setcbreak(self._fd)
        self._thread = threading.Thread(target=self._listen_function, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_exc):
        """退出上下文：停止监听线程、恢复终端设置。

        Example:
            >>> # 自动在 with 块结束时调用
        """
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=0.5)
        # 恢复终端原始设置
        if self._old_settings is not None:
            termios.tcsetattr(self._fd, termios.TCSADRAIN, self._old_settings)
            self._old_settings = None

    # -- pause/resume for interactive input --------------------------------

    def pause(self):
        """暂停监听，允许其他代码（如权限提示）读取 stdin。

        Returns:
            None

        Example:
            >>> listener.pause()
            >>> # 现在可以安全地从 stdin 读取用户输入
        """
        self._paused.set()

    def resume(self):
        """恢复监听（交互式输入完成后调用）。

        Returns:
            None

        Example:
            >>> listener.resume()
        """
        self._paused.clear()

    # -- non-blocking ESC check for main thread ----------------------------

    def check_esc_nonblocking(self) -> bool:
        """从主线程非阻塞检查 ESC 键。

        在事件 yield 之间调用此方法，当主线程未阻塞时使用
        （如流式输出期间）。此时后台线程应已暂停，避免两个
        线程同时读取 stdin。

        Returns:
            检测到 ESC 返回 True

        Example:
            >>> if listener.check_esc_nonblocking():
            ...     break  # 用户按了 ESC，中断操作
        """
        if self.pressed:
            return True
        while self._has_data(0):
            b = os.read(self._fd, 1)
            if b == b'\x1b':
                # 判断是单独 ESC 还是转义序列
                if self._has_data(0.05):
                    self._clear_unread_data()  # 转义序列，清空并忽略
                    continue
                # 真正的 ESC 按键
                self.pressed = True
                if self._on_cancel:
                    self._on_cancel()
                return True
            # 非 ESC 字节：丢弃
        return False

    # -- internal ---------------------------------------------------------

    def _read_byte(self) -> bytes:
        """从文件描述符直接读取单个字节（无缓冲）。

        Returns:
            读取到的单字节

        Example:
            >>> b = listener._read_byte()
        """
        return os.read(self._fd, 1)

    def _has_data(self, timeout: float) -> bool:
        """检查文件描述符在指定超时内是否有数据可读。

        Args:
            timeout: 等待超时（秒）

        Returns:
            有数据可读返回 True

        Example:
            >>> listener._has_data(0.05)
            False
        """
        return bool(select.select([self._fd], [], [], timeout)[0])

    def _clear_unread_data(self):
        """清空文件描述符中所有立即可用的字节。

        这应该是在暂停或停止监听前，把终端缓冲区里残留的未读按键数据丢弃掉，避免恢复正常模式后这些"脏数据"突然被 shell 或程序读到产生异常行为。
        os.read(self._fd, 64) 读出来但不使用，纯粹是丢弃。

        为什么是 64 字节：

        一次普通按键是 1 字节，一个特殊键（如方向键）的转义序列最多 6-8 字节
        64 字节足够一次性清掉若干残留按键，又不会阻塞太久
        不需要精确，只要比单次按键大就行，配合外层 while self._has_data(0.01) 循环，多轮读取直到缓冲区为空

        Returns:
            None

        Example:
            >>> listener._clear_unread_data()  # 清空转义序列后续字节
        """
        while self._has_data(0.01):
            os.read(self._fd, 64)

    def _listen_function(self):
        """后台监听线程的主循环。

        持续检查 stdin 是否有数据，检测到 ESC 按键时
        设置 pressed 标志并调用取消回调。
        通过区分裸 ESC 和转义序列（方向键、F 键等）来避免误触。

        Returns:
            None（当检测到 ESC 或收到停止信号时退出）

        Example:
            >>> # 由 __enter__ 在后台线程中启动
        """
        while not self._stop.is_set():
            # 暂停状态时只等待恢复
            if self._paused.is_set():
                self._stop.wait(0.05)
                continue

            if not self._has_data(0.05):
                continue
            # 双重检查暂停状态，避免竞态条件
            if self._paused.is_set():
                continue

            b = self._read_byte()
            if b == b'\x1b':
                # 区分裸 ESC 和转义序列（方向键、F 键、Alt+X 等）
                # 转义序列以 \x1b 开头但后面紧跟更多字节
                if self._has_data(0.05):
                    # 转义序列 — 清空后续字节并忽略
                    self._clear_unread_data()
                    continue
                # 没有后续字节 → 真正的 ESC 按键
                self.pressed = True
                if self._on_cancel:
                    self._on_cancel()
                return
            # 非 ESC 字节：忽略（已消费）。
            # 这是安全的，因为监听器只在不期望交互输入时才活动。


# ---------------------------------------------------------------------------
# Windows fallback: termios/tty are Unix-only; use msvcrt instead.
# ---------------------------------------------------------------------------
if not _HAS_TERMIOS:
    import msvcrt

    class EscListener:  # type: ignore[no-redef]
        """Windows 版本的 ESC 键监听器，使用 msvcrt 实现（无需终端原始模式）。

        Args:
            on_cancel: ESC 按下时的回调函数

        Example:
            >>> listener = EscListener(on_cancel=cancel_fn)
            >>> with listener:
            ...     # Windows 环境下的监听
            ...     pass
        """

        def __init__(self, on_cancel_fn: Callable[[], None] | None = None):
            """初始化 Windows ESC 监听器。

            Args:
                on_cancel: ESC 按下时的回调

            Example:
                >>> listener = EscListener(on_cancel=lambda: print("cancelled"))
            """
            self.pressed = False
            self._on_cancel_hook = on_cancel_fn
            self._stop = threading.Event()
            self._paused = threading.Event()   # set = 暂停, clear = 运行
            self._thread: threading.Thread | None = None

        # -- context manager --------------------------------------------------

        def __enter__(self):
            """进入上下文：启动监听线程。

            Returns:
                self

            Example:
                >>> with EscListener() as listener:
                ...     pass
            """
            self.pressed = False
            self._stop.clear()
            self._paused.clear()
            # 启动一个线程来监听 ESC 键，使用 msvcrt.kbhit() 和 msvcrt.getch() 检测按键
            self._thread = threading.Thread(target=self._listen, daemon=True)
            self._thread.start()
            return self

        def __exit__(self, *_exc):
            """退出上下文：停止监听线程。

            Example:
                >>> # 自动在 with 块结束时调用
            """
            self._stop.set()
            if self._thread is not None:
                self._thread.join(timeout=0.5)

        # -- pause/resume for interactive input --------------------------------

        def pause(self):
            """暂停监听，允许其他代码读取 stdin。

            Returns:
                None

            Example:
                >>> listener.pause()
            """
            self._paused.set()

        def resume(self):
            """恢复监听。

            Returns:
                None

            Example:
                >>> listener.resume()
            """
            self._paused.clear()

        # -- non-blocking ESC check for main thread ----------------------------

        def check_esc_nonblocking(self) -> bool:
            """从主线程非阻塞检查 ESC 键（Windows 版本）。

            Returns:
                检测到 ESC 返回 True

            Example:
                >>> if listener.check_esc_nonblocking():
                ...     break
            """
            if self.pressed:
                return True
            while msvcrt.kbhit():
                if msvcrt.getch() == b'\x1b':
                    self.pressed = True
                    if self._on_cancel_hook:
                        self._on_cancel_hook()
                    return True
            return False

        # -- internal ---------------------------------------------------------

        def _listen(self):
            """Windows 版本的后台监听线程主循环。

            使用 msvcrt.kbhit() 和 msvcrt.getch() 检测按键。

            Returns:
                None（当检测到 ESC 或收到停止信号时退出）

            Example:
                >>> # 由 __enter__ 在后台线程中启动
            """
            while not self._stop.is_set():
                # 暂停状态时只等待恢复
                if self._paused.is_set():
                    self._stop.wait(0.05)
                    continue
                if not msvcrt.kbhit():
                    self._stop.wait(0.05)
                    continue
                # 双重检查暂停状态
                if self._paused.is_set():
                    continue
                if msvcrt.getch() == b'\x1b':
                    self.pressed = True
                    if self._on_cancel_hook:
                        self._on_cancel_hook()
                    return
