"""后台工作者管理模块 — 管理协调者模式下的异步工作者任务。

本模块实现了多线程的工作者（worker）管理系统，支持：
- 启动后台工作者执行 AI 任务
- 继续已完成的工作者会话
- 停止正在运行的工作者
- 收集工作者完成通知（XML 格式）

工作者通过独立的 Engine 实例运行，完成后生成 <task-notification>
格式的通知消息，由协调者消费。
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from queue import Empty, Queue
from typing import Callable
from xml.sax.saxutils import escape

from .llm_engine import AbortedError, LLMEngine


@dataclass
class WorkerUsage:
    """工作者任务的资源使用统计。

    Args:
        total_tokens: 总 token 消耗
        tool_uses: 工具调用次数
        duration_ms: 运行时长（毫秒）

    Example:
        >>> usage = WorkerUsage(total_tokens=5000, tool_uses=3, duration_ms=12000)
    """
    total_tokens: int = 0
    tool_uses: int = 0
    duration_ms: int = 0


@dataclass
class LLMWorkerTask:
    """单个工作者任务的状态与数据。

    Args:
        task_id: 任务唯一标识
        description: 任务描述
        engine: 工作者使用的 AI 引擎实例
        status: 任务状态（idle/running/completed/failed/killed）
        summary: 任务完成摘要
        result: 任务执行结果文本
        usage: 资源使用统计
        thread: 工作者运行线程

    Example:
        >>> task = WorkerTask(task_id="agent-abc123", description="查找 bug",
        ...     engine=worker_engine)
    """
    task_id: str
    description: str
    llm_engine: LLMEngine # 大模型引擎实例，负责执行任务
    status: str = "idle"
    summary: str = ""
    result: str = ""
    usage: WorkerUsage = field(default_factory=WorkerUsage)
    thread: threading.Thread | None = None


class WorkerManager:
    """后台工作者管理器，管理工作者的生命周期和通知。

    负责创建工作者引擎实例、启动后台线程执行任务、
    收集完成通知并提供给协调者消费。

    Args:
        build_worker_engine: 工厂函数，用于创建新的工作者引擎实例

    Example:
        >>> manager = WorkerManager(build_worker_engine=create_engine)
        >>> result = manager.spawn(description="分析代码", prompt="请分析...")
    """

    def __init__(self, build_worker_engine_fn: Callable[[], object]):
        """初始化工作者管理器。"""
        self._build_worker_engine_fn: Callable[[], object] = build_worker_engine_fn
        self._llm_tasks: dict[str, LLMWorkerTask] = {}  # task_id -> WorkerTask 映射
        self._task_lock = threading.Lock()  # 保护 _tasks 字典的线程锁
        self._notifications_queue: Queue[str] = Queue()  # 完成通知队列

    def spawn(
        self,
        *,
        description: str,
        prompt: str,
        subagent_type: str = "worker",
    ) -> dict[str, str]:
        """启动一个新的后台工作者任务。

        创建新的引擎实例并在后台线程中执行给定的提示词。

        Args:
            description: 任务描述（用于通知和日志）
            prompt: 交给工作者执行的提示词
            subagent_type: 子代理类型（当前仅支持 "worker"）

        Returns:
            包含 task_id、status 和 description 的字典

        Raises:
            ValueError: 当 subagent_type 不是 "worker" 时

        Example:
            >>> result = manager.spawn(description="搜索文件", prompt="找到所有 TODO")
            >>> result["task_id"]
            "agent-a1b2c3d4"
        """
        if subagent_type != "worker":
            raise ValueError("Only subagent_type='worker' is supported.")

        llm_task = LLMWorkerTask(
            task_id=f"agent-{uuid.uuid4().hex[:8]}",
            description=description.strip() or "Worker task",
            llm_engine=self._build_worker_engine_fn(),
        )
        with self._task_lock:
            self._llm_tasks[llm_task.task_id] = llm_task

        self._start(llm_task, prompt)

        return {
            "task_id": llm_task.task_id,
            "status": "started",
            "description": llm_task.description,
        }

    def continue_task(self, *, task_id: str, message: str) -> dict[str, str]:
        """继续一个已完成（空闲）的工作者任务。

        向已完成的工作者发送新消息继续执行，复用其上下文。

        Args:
            task_id: 要继续的任务 ID
            message: 发送给工作者的新消息

        Returns:
            包含 task_id、status 和 description 的字典

        Raises:
            ValueError: 当任务正在运行时

        Example:
            >>> manager.continue_task(task_id="agent-abc", message="继续分析第二个文件")
        """
        task: LLMWorkerTask = self._get_task(task_id)
        if self._task_is_running(task):
            raise ValueError("Task is still running. Wait for it to finish before continuing it.")
        self._start(task, message)
        return {
            "task_id": task.task_id,
            "status": "started",
            "description": task.description,
        }

    def stop_task(self, *, task_id: str) -> dict[str, str]:
        """停止一个正在运行的工作者任务。

        通过调用引擎的 abort() 方法来中断任务执行。

        Args:
            task_id: 要停止的任务 ID

        Returns:
            包含 task_id、status 和 description 的字典

        Example:
            >>> manager.stop_task(task_id="agent-abc")
            {"task_id": "agent-abc", "status": "stopping", ...}
        """
        task: LLMWorkerTask = self._get_task(task_id)
        if not self._task_is_running(task):
            return {
                "task_id": task.task_id,
                "status": task.status or "idle",
                "description": task.description,
            }
        try:
            task.llm_engine.abort()  # 触发引擎中断
        except Exception:
            pass
        return {
            "task_id": task.task_id,
            "status": "stopping",
            "description": task.description,
        }

    def get_all_notifications(self) -> list[str]:
        """清空并返回所有待处理的工作者完成通知。

        非阻塞地从通知队列中取出所有可用通知, 在main.py._drain_worker_notifications()函数中消费。

        Returns:
            通知 XML 字符串列表

        Example:
            >>> notifications = manager.drain_notifications()
            >>> for n in notifications:
            ...     print(n)  # <task-notification>...</task-notification>
        """
        drained: list[str] = []
        while True:
            try:
                drained.append(self._notifications_queue.get_nowait())
            except Empty:
                return drained

    def has_running_tasks(self) -> bool:
        """检查是否有正在运行的工作者任务。

        Returns:
            有运行中的任务返回 True

        Example:
            >>> manager.has_running_tasks()
            False
        """
        with self._task_lock:
            return any(self._task_is_running(task) for task in self._llm_tasks.values())

    def _get_task(self, task_id: str) -> LLMWorkerTask:
        """按 ID 获取工作者任务，不存在则抛出异常。

        Args:
            task_id: 任务 ID

        Returns:
            WorkerTask 实例

        Raises:
            ValueError: 任务 ID 不存在时

        Example:
            >>> task = manager._get_task("agent-abc")
        """
        with self._task_lock:
            task = self._llm_tasks.get(task_id)
        if task is None:
            raise ValueError(f"Unknown task id: {task_id}")
        return task

    @staticmethod
    def _task_is_running(task: LLMWorkerTask) -> bool:
        """判断任务是否正在运行（线程存活）。

        Args:
            task: 工作者任务实例

        Returns:
            线程存在且存活返回 True

        Example:
            >>> WorkerManager._is_running(task)
            True
        """
        return task.thread is not None and task.thread.is_alive()

    def _start(self, llm_task: LLMWorkerTask, prompt: str) -> None:
        """启动工作者任务的后台执行线程。

        重置任务状态并创建守护线程来运行任务。

        Args:
            task: 工作者任务实例
            prompt: 要执行的提示词

        Returns:
            None

        Example:
            >>> manager._start(task, "请分析代码")
        """
        llm_task.status = "running"
        llm_task.summary = ""
        llm_task.result = ""
        llm_task.usage = WorkerUsage()
        llm_task.thread = threading.Thread(
            target=self._run_task,
            name=llm_task.task_id,
            args=(llm_task, prompt),
            daemon=True,  # 守护线程，主进程退出时自动终止
        )
        llm_task.thread.start()

    def _run_task(self, llm_task: LLMWorkerTask, prompt: str) -> None:
        """在后台线程中实际执行工作者任务。

        遍历引擎的事件流，收集文本输出和使用量统计，
        任务完成后生成通知放入通知队列。

        Args:
            task: 工作者任务实例
            prompt: 要执行的提示词

        Returns:
            None

        Example:
            >>> # 由 _start 方法通过线程调用，不直接使用
        """
        started = time.monotonic()
        parts: list[str] = []
        total_tokens = 0
        tool_uses = 0
        try:
            """
            for event in task.llm_engine.submit(prompt):
                ...
            这里调用了Engine.submit() 方法。它启动了一个完整的 agent 循环（调用 LLM → 执行工具 → 回传结果 → 继续循环），以流式事件生成器的形式返回结果。

            _run_task 本身只是消费这个生成器的事件流：
                "text" → 收集文本输出
                "tool_call" → 计数工具调用次数
                "usage" → 累计 token 消耗
                "error" → 收集错误信息

            所以真正的"执行"发生在 Engine.submit() 内部（定义在 engine.py），那里是 LLM 调用 + 工具执行的 agentic 循环。_run_task 只是在后台线程中驱动这个循环并汇总结果
            """
            for event in llm_task.llm_engine.submit_user_query(prompt):
                event_kind = event[0]
                if event_kind == "text":
                    parts.append(event[1])
                elif event_kind == "tool_call":
                    tool_uses += 1
                elif event_kind == "usage":
                    # 累计所有类型的 token 消耗
                    usage = event[1]
                    total_tokens += (
                        int(getattr(usage, "input_tokens", 0) or 0)
                        + int(getattr(usage, "output_tokens", 0) or 0)
                        + int(getattr(usage, "cache_read_input_tokens", 0) or 0)
                        + int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
                    )
                elif event_kind == "error":
                    parts.append(event[1])
            status = "completed"
            summary = f'Agent "{llm_task.description}" completed'
        except AbortedError:
            # 被主动停止
            status = "killed"
            summary = f'Agent "{llm_task.description}" was stopped'
        except Exception as exc:
            # 异常失败
            status = "failed"
            summary = f'Agent "{llm_task.description}" failed: {exc}'
            parts.append(str(exc))

        # 更新任务最终状态
        llm_task.status = status
        llm_task.summary = summary
        llm_task.result = "".join(parts).strip() # 如果是text, 直接显示出来
        llm_task.usage = WorkerUsage(
            total_tokens=total_tokens,
            tool_uses=tool_uses,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        # 后台worker将完成通知放入队列供协调者消费
        self._notifications_queue.put(self._render_notification(llm_task))

    def _render_notification(self, task: LLMWorkerTask) -> str:
        """将任务完成信息渲染为 XML 格式的通知字符串。

        生成 <task-notification> 格式的 XML，包含任务 ID、状态、
        摘要、结果和使用量统计。

        Args:
            task: 已完成的工作者任务实例

        Returns:
            XML 格式的通知字符串

        Example:
            >>> xml = manager._render_notification(task)
            >>> "<task-notification>" in xml
            True
        """
        parts = [
            "<task-notification>",
            f"<task-id>{escape(task.task_id)}</task-id>",
            f"<status>{escape(task.status)}</status>",
            f"<summary>{escape(task.summary)}</summary>",
        ]

        if task.result:
            parts.append(f"<result>{escape(task.result)}</result>")

        parts.extend(
            [
                "<usage>",
                f"  <total_tokens>{task.usage.total_tokens}</total_tokens>",
                f"  <tool_uses>{task.usage.tool_uses}</tool_uses>",
                f"  <duration_ms>{task.usage.duration_ms}</duration_ms>",
                "</usage>",
                "</task-notification>",
            ]
        )
        return "\n".join(parts)
