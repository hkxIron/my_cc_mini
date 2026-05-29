"""
Agent 工具模块。

提供后台工作器（Worker）的管理工具集，包括：
- AgentTool: 创建并派遣后台工作器执行研究、实现或验证任务
- SendMessageTool: 向已有的空闲工作器发送后续指令
- TaskStopTool: 停止正在运行的工作器
"""

from __future__ import annotations

import json

from .base import Tool, ToolResult
from ..worker_manager import WorkerManager


class AgentTool(Tool):
    """
    派遣后台工作器工具。

    创建一个新的后台工作器来执行研究、实现或验证任务。
    调用后立即返回 task_id，最终结果会通过 <task-notification> 消息异步到达。

    Example:
        >>> tool = AgentTool(manager)
        >>> result = tool.execute(description="搜索代码", prompt="查找所有包含 TODO 的文件")
        >>> # result.content 包含 JSON 格式的 task_id 等信息
    """

    name = "Agent"
    # 后台任务工作器
    description = (
        "Spawn a background worker for research, implementation, or "
        "verification. Returns immediately with a task_id. Final results "
        "arrive later as a <task-notification> user message."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "description": {"type": "string", "description": "Short label for the worker task"},
            "prompt": {"type": "string", "description": "Self-contained instructions for the worker"},
            "subagent_type": {
                "type": "string",
                "enum": ["worker"],
                "default": "worker",
                "description": "Only 'worker' is currently supported",
            },
        },
        "required": ["description", "prompt"],
    }

    def __init__(self, manager: WorkerManager):
        """
        初始化 AgentTool。

        Args:
            manager: 工作器管理器实例，用于管理后台工作器的生命周期
        """
        self._manager: WorkerManager = manager

    def execute(
        self,
        description: str,
        prompt: str,
        subagent_type: str = "worker",
    ) -> ToolResult:
        """
        派遣一个新的后台工作器。

        Args:
            description: 任务的简短标签描述
            prompt: 发给工作器的完整自包含指令
            subagent_type: 工作器类型，目前仅支持 "worker"

        Returns:
            ToolResult，content 为 JSON 格式的任务信息（含 task_id）

        Example:
            >>> result = tool.execute(description="分析日志", prompt="分析最近的错误日志")
            >>> import json
            >>> payload = json.loads(result.content)
            >>> payload["task_id"]
            'task_abc123'
        """
        try:
            # 通过创建新线程来执行任务, 注意，并不是直接执行，而是创建一个后台任务，立即返回 task_id，最终结果会通过 <task-notification> 消息异步到达
            payload: dict[str, str] = self._manager.spawn(description=description, prompt=prompt, subagent_type=subagent_type,)
        except ValueError as exc:
            return ToolResult(content=f"Error: {exc}", is_error=True)
        return ToolResult(content=json.dumps(payload, ensure_ascii=False))


class SendMessageTool(Tool):
    """
    向已有工作器发送消息工具。

    当工作器已完成一次报告并处于空闲状态时，使用此工具发送后续指令，
    让工作器执行下一步操作。

    Example:
        >>> tool = SendMessageTool(manager)
        >>> result = tool.execute(to="task_abc123", message="继续分析第二部分")
    """

    name = "SendMessage"
    description = (
        "Continue an existing idle worker by task_id. Use this after a worker "
        "has already reported back and you want it to take another step."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "to": {"type": "string", "description": "Worker task id to continue"},
            "message": {"type": "string", "description": "Next self-contained instruction"},
        },
        "required": ["to", "message"],
    }

    def __init__(self, manager: WorkerManager):
        """
        初始化 SendMessageTool。

        Args:
            manager: 工作器管理器实例
        """
        self._manager = manager

    def execute(self, to: str, message: str) -> ToolResult:
        """
        向指定工作器发送后续指令。

        Args:
            to: 目标工作器的 task_id
            message: 下一步的完整自包含指令

        Returns:
            ToolResult，content 为 JSON 格式的任务状态信息

        Example:
            >>> result = tool.execute(to="task_abc123", message="总结结果")
            >>> result.is_error
            False
        """
        try:
            # 通过管理器继续已有任务
            payload = self._manager.continue_task(task_id=to, message=message)
        except ValueError as exc:
            return ToolResult(content=f"Error: {exc}", is_error=True)
        return ToolResult(content=json.dumps(payload, ensure_ascii=False))


class TaskStopTool(Tool):
    """
    停止工作器工具。

    通过 task_id 停止一个正在运行的后台工作器。

    Example:
        >>> tool = TaskStopTool(manager)
        >>> result = tool.execute(task_id="task_abc123")
    """

    name = "TaskStop"
    description = "Stop a running worker by task_id."
    input_schema = {
        "type": "object",
        "properties": {
            "task_id": {"type": "string", "description": "Worker task id"},
        },
        "required": ["task_id"],
    }

    def __init__(self, manager: WorkerManager):
        """
        初始化 TaskStopTool。

        Args:
            manager: 工作器管理器实例
        """
        self._manager = manager

    def execute(self, task_id: str) -> ToolResult:
        """
        停止指定的后台工作器。

        Args:
            task_id: 要停止的工作器的任务 ID

        Returns:
            ToolResult，content 为 JSON 格式的停止结果信息

        Example:
            >>> result = tool.execute(task_id="task_abc123")
            >>> result.is_error
            False
        """
        try:
            # 通过管理器停止指定任务
            payload = self._manager.stop_task(task_id=task_id)
        except ValueError as exc:
            return ToolResult(content=f"Error: {exc}", is_error=True)
        return ToolResult(content=json.dumps(payload, ensure_ascii=False))
