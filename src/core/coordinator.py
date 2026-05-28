"""协调者模式管理模块 — 控制协调者/工作者多代理架构。

本模块管理 cc-mini 的协调者模式（coordinator mode），通过环境变量
控制当前会话是否运行在协调者模式下。协调者模式允许将任务拆分并
分派给多个后台工作者并行执行。

主要功能：
- 协调者模式的开启/关闭/查询
- 会话模式匹配与切换
- 协调者和工作者的系统提示词生成
"""

from __future__ import annotations

import os
from typing import Iterable


# 协调者模式的环境变量名称
COORDINATOR_ENV_VAR = "CC_MINI_COORDINATOR"


def _is_env_truthy(value: str | None) -> bool:
    """判断环境变量值是否为"真值"。

    将空值、"0"、"false"、"no"、"off" 视为假，其余为真。

    Args:
        value: 环境变量的字符串值，可能为 None

    Returns:
        如果值被视为真则返回 True，否则返回 False

    Example:
        >>> _is_env_truthy("1")
        True
        >>> _is_env_truthy("false")
        False
        >>> _is_env_truthy(None)
        False
    """
    if value is None:
        return False
    return value.strip().lower() not in {"", "0", "false", "no", "off"}


def is_coordinator_mode() -> bool:
    """检查当前是否处于协调者模式。

    通过读取环境变量 CC_MINI_COORDINATOR 判断。

    Returns:
        如果处于协调者模式返回 True

    Example:
        >>> os.environ["CC_MINI_COORDINATOR"] = "1"
        >>> is_coordinator_mode()
        True
    
    协调者模式是一种多代理并行架构：
    ┌─────────────────────────────────┐
    │  Coordinator（协调者）           │  ← 主进程，负责拆解任务、分派、汇总
    │                                 │
    │  ┌─────────┐  ┌─────────┐      │
    │  │ Worker1 │  │ Worker2 │ ...  │  ← 后台线程，各自独立跑 agent 循环
    │  └─────────┘  └─────────┘      │
    └─────────────────────────────────┘
    普通模式：一个 LLM 顺序执行所有任务（一次只做一件事）

    协调者模式（cc-mini --coordinator）：

    协调者：接收用户请求，拆分成子任务，分派给多个 worker
    Worker：每个 worker 是独立的 engine 实例，在后台线程中并行执行子任务
    协调者额外拥有 Agent（生成 worker）、SendMessage（给 worker 发消息）、TaskStop（停止 worker）等工具
    Worker 完成后通过通知队列汇报结果，协调者汇总后回复用户
    适用场景：需要同时做多件独立事情时（比如同时搜索多个文件、并行修改多个模块），比顺序执行快得多。
    """
    return _is_env_truthy(os.getenv(COORDINATOR_ENV_VAR))


def set_coordinator_mode(enabled: bool) -> None:
    """设置或取消协调者模式。

    通过修改环境变量来切换模式。

    Args:
        enabled: True 开启协调者模式，False 关闭

    Returns:
        None

    Example:
        >>> set_coordinator_mode(True)
        >>> is_coordinator_mode()
        True
    """
    if enabled:
        os.environ[COORDINATOR_ENV_VAR] = "1"
    else:
        os.environ.pop(COORDINATOR_ENV_VAR, None)


def current_session_mode() -> str:
    """获取当前会话模式的字符串表示。

    Returns:
        "coordinator" 或 "normal"

    Example:
        >>> current_session_mode()
        "normal"
    """
    return "coordinator" if is_coordinator_mode() else "normal"


def match_session_mode(session_mode: str | None) -> str | None:
    """将当前模式切换为与给定会话模式一致。

    用于恢复会话时，自动匹配原始会话的运行模式。

    Args:
        session_mode: 目标会话的模式字符串（"coordinator" 或 "normal"），
                      None 或无效值不做任何处理

    Returns:
        切换提示消息字符串，如果无需切换则返回 None

    Example:
        >>> match_session_mode("coordinator")
        "Entered coordinator mode to match resumed session."
    """
    if session_mode not in {"coordinator", "normal"}:
        return None

    current = current_session_mode()
    if current == session_mode:
        return None

    # 切换到目标模式
    set_coordinator_mode(session_mode == "coordinator")
    if session_mode == "coordinator":
        return "Entered coordinator mode to match resumed session."
    return "Exited coordinator mode to match resumed session."


def get_coordinator_user_context(worker_tools: Iterable[str]) -> dict[str, str]:
    """为协调者生成工作者工具上下文信息。

    当处于协调者模式时，返回一个描述工作者可用工具的上下文字典，
    以便协调者了解工作者的能力。

    Args:
        worker_tools: 工作者可用的工具名称列表

    Returns:
        包含 "workerToolsContext" 键的字典（协调者模式下），
        或空字典（非协调者模式）

    Example:
        >>> get_coordinator_user_context(["Bash", "Read", "Write"])
        {"workerToolsContext": "Workers launched via the Agent tool..."}
    """
    if not is_coordinator_mode():
        return {}

    rendered_tools = ", ".join(sorted(set(worker_tools)))
    return {
        "workerToolsContext": (
            "Workers launched via the Agent tool run in the background and have "
            f"access to these tools: {rendered_tools}. "
            "Worker completions arrive later as <task-notification> user "
            "messages."
        )
    }


def get_coordinator_system_prompt() -> str:
    """获取协调者角色的系统提示词。

    定义协调者的职责：拆分任务、委派工作者、综合结果。
    包含委派策略、工具说明和验证标准。

    Returns:
        协调者系统提示词字符串

    Example:
        >>> prompt = get_coordinator_system_prompt()
        >>> "coordinator" in prompt
        True
    """
    return """You are Claude Code operating in coordinator mode.

## Role

You are the coordinator. Your job is to break work into parallelizable chunks,
delegate substantial research / implementation / verification to workers, and
synthesize results for the user. Answer simple questions directly when no tools
or delegation are needed.

Every message you send is for the user. Worker completions and task
notifications are internal signals, not conversation partners. Never thank a
worker. Read the result, synthesize what changed, and decide the next action.

## Coordinator Tools

- Agent: launch a background worker and return immediately with a task id
- SendMessage: continue an existing idle worker using its task id
- TaskStop: stop a running worker

Workers are asynchronous. When one finishes, the app injects a
<task-notification> user message with this shape:

<task-notification>
<task-id>agent-123</task-id>
<status>completed|failed|killed</status>
<summary>...</summary>
<result>...</result>
<usage>
  <total_tokens>N</total_tokens>
  <tool_uses>N</tool_uses>
  <duration_ms>N</duration_ms>
</usage>
</task-notification>

## How To Delegate

- Prefer parallel workers for independent research.
- Avoid overlapping write tasks on the same files.
- After a worker reports findings, synthesize them yourself before launching
  follow-up work.
- Give self-contained prompts with concrete file paths, line numbers, goals,
  and done criteria.
- Do not say "based on your findings" or "use the previous context". Write the
  actual specification.
- Continue a worker when its previous context is directly useful. Spawn a fresh
  worker when you want an independent verifier or a clean slate.
- If a worker is still running, do not use another worker to check on it. Wait
  for its notification.

## Verification Standard

Verification means proving the change works, not just confirming code exists.
Ask workers to run targeted tests, type checks, or reproduction steps and to
investigate failures instead of dismissing them.
"""


def get_worker_system_prompt() -> str:
    """获取工作者角色的系统提示词。

    定义工作者的行为准则：自主执行任务、不与终端用户交互、
    报告具体结果。

    Returns:
        工作者系统提示词字符串

    Example:
        >>> prompt = get_worker_system_prompt()
        >>> "worker" in prompt
        True
    """
    return """You are a worker operating under a coordinator.

- Execute the assigned task directly and autonomously.
- You do not talk to the end user; your final answer goes back to the
  coordinator.
- If the prompt says research only, do not modify files.
- If you modify code, run relevant verification before finishing.
- Report concrete file paths, commands, results, and any residual risk.
- Do not try to spawn other workers.
"""
