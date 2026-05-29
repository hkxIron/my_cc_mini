"""
引擎模块：负责管理 LLM 对话循环与工具调用流程。

本模块实现了 cc-mini 的核心对话引擎 (Engine)，包括：
- 用户输入 -> LLM 调用 -> 工具执行 -> 结果回传的完整循环
- 流式文本输出
- 自动重试机制
- 中止/取消回合功能
- 消息内容的标准化处理

典型用法:
    llm_engine = LLMEngine(tools=tools, system_prompt="...", permission_checker=checker)
    for event in llm_engine.submit("你好"):
        event_type = event[0]
        if event_type == "text":
            print(event[1], end="")
"""

from __future__ import annotations
import time
from typing import TYPE_CHECKING, Any, Iterator

from core.cost_tracker import CostTracker
from core.llm import LLMMessage
from core.session import SessionStore
from .config import DEFAULT_MODEL, default_max_tokens_for_model, resolve_model
from .llm import LLMClient
from .tools.base import Tool, ToolResult
from .permissions import PermissionChecker

if TYPE_CHECKING:
    from .cost_tracker import CostTracker
    from .session import SessionStore

# 最大重试次数
_MAX_RETRIES = 3
# 每次重试的等待时间（秒），依次递增
_RETRY_BACKOFF = (1, 3, 10)


class AbortedError(Exception):
    """Raised when the current turn is aborted by the user (Esc / Ctrl+C)."""


def _normalize_content_block(block: Any) -> dict[str, Any]:
    """
    将 SDK 内容块转换为纯 API 字典格式。

    Anthropic 兼容后端可能会拒绝 SDK 特有的对象字段，
    因此只保留我们实际需要回传的线路字段。

    Args:
        block: SDK 返回的内容块，可能是 dict 或 SDK 对象

    Returns:
        标准化后的字典，只包含必要的 API 字段

    Example:
        >>> _normalize_content_block({"type": "text", "text": "hello"})
        {"type": "text", "text": "hello"}
    """
    if isinstance(block, dict):
        normalized = dict(block)
    else:
        # 从 SDK 对象中提取已知字段
        normalized = {}
        for field in (
            "type", "text", "id", "name", "input", "tool_use_id",
            "content", "is_error", "source",
        ):
            if hasattr(block, field):
                normalized[field] = getattr(block, field)

    block_type = normalized.get("type")
    # 根据不同类型返回精简的字典
    if block_type == "text":
        return {"type": "text", "text": normalized.get("text", "")}
    if block_type == "tool_use":
        return {
            "type": "tool_use",
            "id": normalized.get("id", ""),
            "name": normalized.get("name", ""),
            "input": _normalize_json_value(normalized.get("input", {})),
        }
    if block_type == "tool_result":
        result = {
            "type": "tool_result",
            "tool_use_id": normalized.get("tool_use_id", ""),
            "content": _normalize_json_value(normalized.get("content", "")),
        }
        if "is_error" in normalized:
            result["is_error"] = bool(normalized["is_error"])
        return result
    if block_type == "image":
        return {
            "type": "image",
            "source": _normalize_json_value(normalized.get("source", {})),
        }
    # 未知类型：保留所有非 None 字段
    return {
        key: _normalize_json_value(value)
        for key, value in normalized.items()
        if value is not None
    }


def _normalize_json_value(value: Any) -> Any:
    """
    递归标准化 JSON 值，将 SDK 对象转换为可序列化的基本类型。

    支持的转换：
    - 基本类型直接返回
    - dict/list 递归处理
    - Pydantic 模型通过 model_dump()/dict() 转换
    - 普通对象通过 __dict__ 转换

    Args:
        value: 待标准化的任意值

    Returns:
        可 JSON 序列化的 Python 基本类型

    Example:
        >>> _normalize_json_value({"key": "value"})
        {"key": "value"}
    """
    # 基本类型直接返回
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict): # 序列化dict
        return {str(k): _normalize_json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)): # 序列化list/tuple
        return [_normalize_json_value(item) for item in value]
    # 尝试 Pydantic v2 的 model_dump
    if hasattr(value, "model_dump"):
        return _normalize_json_value(value.model_dump())
    # 尝试 Pydantic v1 的 dict
    if hasattr(value, "dict"):
        return _normalize_json_value(value.dict())
    # 尝试从 __dict__ 中提取非私有、非可调用的属性
    if hasattr(value, "__dict__"):
        data = {
            key: val for key, val in vars(value).items()
                if not key.startswith("_") and not callable(val)
        }
        if data:
            return _normalize_json_value(data)
    return value


def _normalize_message_content(content: Any) -> Any:
    """
    标准化消息内容，处理字符串、列表等不同格式。

    Args:
        content: 消息内容，可能是纯字符串、内容块列表或其他格式

    Returns:
        标准化后的消息内容

    Example:
        >>> _normalize_message_content("hello")
        "hello"
        >>> _normalize_message_content([{"type": "text", "text": "hi"}])
        [{"type": "text", "text": "hi"}]
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return [_normalize_content_block(block) for block in content]
    return _normalize_json_value(content)


class LLMEngine:
    """
    对话引擎：管理用户输入、LLM 调用、工具执行的完整循环。

    LLMEngine 是 cc-mini 的核心组件，负责：
    1. 维护对话历史 (messages)
    2. 调用 LLM 并流式输出文本
    3. 解析工具调用请求并执行工具
    4. 处理权限检查、成本追踪、会话持久化
    5. 支持中止和取消回合操作

    Example:
        >>> engine = LLMEngine(
        ...     tools=[bash_tool, read_tool],
        ...     system_prompt="你是一个助手",
        ...     permission_checker=PermissionChecker(),
        ... )
        >>> for event in engine.submit("列出当前目录文件"):
        ...     if event[0] == "text":
        ...         print(event[1], end="")
    """

    def __init__(self, tools: list[Tool], system_prompt: str,
                 permission_checker: PermissionChecker,
                 provider: str = "openai",
                 #model: str = DEFAULT_MODEL,
                 model: str = "",
                 max_tokens: int | None = None,
                 api_key: str | None = None,
                 base_url: str | None = None,
                 effort: str | None = None,
                 session_store: SessionStore | None = None,
                 cost_tracker: CostTracker | None = None):
        """
        初始化对话引擎。

        Args:
            tools: 可用工具列表
            system_prompt: 系统提示词
            permission_checker: 权限检查器实例
            provider: LLM 提供商 ("openai" 或 "anthropic")
            model: 模型名称，为空则使用默认模型
            max_tokens: 最大输出 token 数，为 None 则根据模型自动设置
            api_key: API 密钥，为 None 则从环境变量读取
            base_url: API 基础 URL，为 None 则使用默认值
            effort: 推理努力程度 ("low"/"medium"/"high")，仅部分模型支持
            session_store: 会话持久化存储，为 None 则不持久化
            cost_tracker: 成本追踪器，为 None 则不追踪

        Example:
            >>> engine = LLMEngine(
            ...     tools=my_tools,
            ...     system_prompt="你是助手",
            ...     permission_checker=checker,
            ...     provider="openai",
            ...     model="deepseek-v3.2",
            ... )
        """
        self._provider = provider
        self._model = resolve_model(model, provider=provider)

        # 如果未指定 max_tokens，根据模型自动确定
        self._max_tokens = max_tokens or default_max_tokens_for_model(
            self._model,
            provider=provider,
        )
        self._effort = effort
        self._client = LLMClient(
            provider=provider,
            api_key=api_key,
            base_url=base_url,
        )
        # 将工具列表转为 name -> tool 的字典，方便按名查找
        self._tool_dict = {t.name: t for t in tools}
        self._system_prompt: str = system_prompt
        self._permissions: PermissionChecker = permission_checker
        self._messages: list[dict] = []
        self._aborted = False
        # 记录当前回合开始时消息列表的长度，用于取消回合时回滚
        self._turn_start_len: int | None = None
        self._active_stream = None  # reference to current HTTP stream
        self._session_store: SessionStore | None = session_store
        self._cost_tracker: CostTracker | None = cost_tracker

    # -- message accessors (for compact / resume / commands) ----------------

    def get_messages(self) -> list[dict]:
        """
        获取当前对话消息列表的副本。

        Returns:
            消息列表的浅拷贝

        Example:
            >>> msgs = engine.get_messages()
            >>> len(msgs)
            4
        """
        return list(self._messages)

    def set_messages(self, messages: list[dict]) -> None:
        """
        设置对话消息列表，对内容进行标准化处理。

        Args:
            messages: 新的消息列表，每条消息需包含 "role" 和 "content" 字段

        Example:
            >>> engine.set_messages([{"role": "user", "content": "你好"}])
        """
        self._messages = [
            {
                "role": message["role"],
                "content": _normalize_message_content(message.get("content", "")),
            }
            for message in messages
        ]

    def get_system_prompt(self) -> str:
        """
        获取当前系统提示词。

        Returns:
            系统提示词字符串

        Example:
            >>> prompt = engine.get_system_prompt()
        """
        return self._system_prompt

    def set_session_store(self, store: SessionStore | None) -> None:
        """
        设置会话持久化存储。

        Args:
            store: 会话存储实例，为 None 则禁用持久化

        Example:
            >>> engine.set_session_store(my_session_store)
        """
        self._session_store = store

    def set_tools(self, tools: list[Tool]) -> None:
        """
        更新可用工具列表。

        Args:
            tools: 新的工具列表

        Example:
            >>> engine.set_tools([new_tool1, new_tool2])
        """
        self._tool_dict: dict[str, Tool] = {t.name: t for t in tools}

    def get_model(self) -> str:
        """
        获取当前使用的模型名称。

        Returns:
            模型名称字符串

        Example:
            >>> engine.get_model()
            "deepseek-v3.2"
        """
        return self._model

    def set_model(self, model: str) -> None:
        """
        切换使用的模型，并自动更新 max_tokens 限制。

        Args:
            model: 新的模型名称

        Example:
            >>> engine.set_model("gpt-4o")
        """
        self._model = resolve_model(model, provider=self._provider)
        # 切换模型后同步更新 max_tokens
        self._max_tokens = default_max_tokens_for_model(
            self._model,
            provider=self._provider,
        )

    def _save_session(self, message: dict) -> None:
        """Append message to session store if available."""
        if self._session_store is not None:
            try:
                self._session_store.append_message(message)
            except Exception:
                pass  # don't break the conversation on I/O errors

    @property
    def messages(self) -> list[dict]:
        """对话消息列表的属性访问器。"""
        return self._messages

    @messages.setter
    def messages(self, value: list[dict]) -> None:
        """对话消息列表的属性设置器。"""
        self._messages = value

    @property
    def system_prompt(self) -> str:
        """系统提示词的属性访问器。"""
        return self._system_prompt

    @system_prompt.setter
    def system_prompt(self, value: str) -> None:
        """系统提示词的属性设置器。"""
        self._system_prompt = value

    def last_assistant_text(self) -> str:
        """
        提取最后一条助手消息的文本内容。

        Returns:
            最后一条助手消息的文本，若无则返回空字符串

        Example:
            >>> engine.last_assistant_text()
            "文件内容如下：..."
        """
        if not self._messages:
            return ""
        last = self._messages[-1]
        if last.get("role") != "assistant":
            return ""
        content = last.get("content", "")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for block in content:
                if hasattr(block, "text"):
                    parts.append(block.text)
                elif isinstance(block, dict) and block.get("type") == "text":
                    parts.append(block.get("text", ""))
            return "".join(parts)
        return ""

    def abort(self):
        """Abort the current turn immediately.

        Matches claude-code-main's AbortController.abort(): sets flag and
        closes the active HTTP stream so the generator unblocks at once.
        """
        self._aborted = True
        # 关闭活跃的 HTTP 流，让流式迭代立即解除阻塞
        if self._active_stream is not None:
            try:
                self._active_stream.close()
            except Exception:
                pass

    def cancel_turn(self):
        """Roll back messages to the state before the current turn started.

        Uses _turn_start_len (set at the beginning of submit()) to restore
        messages to the exact state before the turn. This is more robust than
        trying to walk back individual messages, especially when a turn has
        multiple tool_use/tool_result cycles.
        """
        if self._turn_start_len is not None:
            # 截断消息列表到回合开始时的长度
            del self._messages[self._turn_start_len:]
            self._turn_start_len = None

    def submit_user_query(self, user_input: str | list) -> Iterator[tuple]:
        """Send user message; yield events until the conversation turn completes.

        Yields:
          ("text", str)                         — streamed text chunk, 流式响应
          ("tool_call", name, input)            — before each tool executes
          ("tool_result", name, input, result)  — after each tool executes
          ("waiting",)                          — text done, waiting for tool_use
          ("error", str)                        — non-fatal API error shown to user

        Raises:
          AbortedError — if abort() was called (by Esc listener or Ctrl+C)

        while True:
            # 1.调用 LLM
            llm_resp = call_llm(self._messages, self._system_prompt, self._tool_dict, self._model) 
            tool_uses = extract_tool_calls(llm_resp)

            # 2.没有工具调用，就结束回合，等待下一次 submit() 触发新回合
            if not tool_uses:
                break  # 没有工具调用，结束循环

            # 3. 执行所有工具
            for tool_use in tool_uses:
                result = self._execute_tool(tool_use)
                tool_results.append(result)

            # 4. 将工具结果添加回对话
            self._messages.append({
                "role": "tool_result",
                "content": tool_results
            })
            # 继续循环，让 LLM 处理工具结果

            示例;
            用户: "读取 test.txt 文件"
            AI: [tool_use: read_file]
            工具: [tool_result: "file content"]
            AI: "文件内容是：..."
        """
        self._aborted = False
        # 记录回合开始时的消息数量，用于取消时回滚
        self._turn_start_len = len(self._messages)
        self._messages.append({
            "role": "user",
            "content": _normalize_message_content(user_input),
        })
        # store the user message
        self._save_session(self._messages[-1])

        try:
            while True:
                # 每次循环开始时检查是否已被中止
                if self._aborted:
                    raise AbortedError()

                tool_uses = []

                # API call with retry
                final_full_msg = None
                for attempt in range(_MAX_RETRIES):
                    try:
                        _api_t0 = time.monotonic()
                        with self._client.stream_messages( model=self._model, max_tokens=self._max_tokens,
                            system=self._system_prompt, tools=[t.to_api_schema() for t in self._tool_dict.values()],
                            messages=self._messages, effort=self._effort,) as stream:
                            self._active_stream = stream
                            got_text = False

                            # 逐块读取流式文本,并返回给调用者展示
                            for text in stream.text_stream:
                                if self._aborted:
                                    raise AbortedError()
                                got_text = True
                                yield ("text", text) # 流式响应, 给调用者展示

                            if self._aborted:
                                raise AbortedError()

                            # 文本输出完毕，通知调用者
                            if got_text:
                                yield ("waiting",)

                            # 获取完整的最终响应消息
                            final_full_msg: LLMMessage = stream.get_final_message()
                            _api_elapsed: float = time.monotonic() - _api_t0

                            # Track token usage / cost, 成本追踪
                            if final_full_msg.usage and self._cost_tracker:
                                self._cost_tracker.add_usage(model=self._model,
                                                             usage={
                                                                "input_tokens": getattr(final_full_msg.usage, "input_tokens", 0) or 0,
                                                                "output_tokens": getattr(final_full_msg.usage, "output_tokens", 0) or 0,
                                                                "cache_read_input_tokens": getattr(final_full_msg.usage, "cache_read_input_tokens", 0) or 0,
                                                                "cache_creation_input_tokens": getattr(final_full_msg.usage, "cache_creation_input_tokens", 0) or 0,
                                                             }, 
                                                             api_duration_s=_api_elapsed)
                                yield ("usage", final_full_msg.usage)

                            # 从响应中提取所有工具调用块
                            for block in final_full_msg.content:
                                if _get_block_type(block) == "tool_use":
                                    tool_uses.append(block)
                            # --------------
                        break  # success, exit retry loop
                    except AbortedError:
                        raise
                    except Exception as e:
                        # 认证错误不可重试，直接报错返回
                        if self._client.is_authentication_error(e):
                            self._messages.pop()
                            yield ("error", f"Authentication failed: {self._client.error_message(e)}")
                            return
                        # 可重试错误：等待后重试
                        if self._client.is_retryable_error(e):
                            if attempt < _MAX_RETRIES - 1:
                                wait = _RETRY_BACKOFF[attempt]
                                yield ("error", f"API error, retrying in {wait}s... ({self._client.error_message(e)})")
                                time.sleep(wait)
                            else:
                                self._messages.pop()
                                yield ("error", f"API error after {_MAX_RETRIES} retries: {self._client.error_message(e)}")
                                return
                            continue
                        # 其他 API 错误不可重试
                        if self._client.is_api_error(e):
                            self._messages.pop()
                            yield ("error", f"API error: {self._client.error_message(e)}")
                            return
                        # 非 API 错误但已被中止
                        if self._aborted:
                            raise AbortedError()
                        raise
                    finally:
                        # 无论成功失败都清除活跃流引用
                        self._active_stream = None
                # end-while of API call with retry loop

                # 若所有重试都失败且 final 为 None，终止本回合
                if final_full_msg is None:
                    self._messages.pop()
                    return

                # 将助手回复追加到消息历史
                self._messages.append({
                    "role": "assistant",
                    "content": _normalize_message_content(final_full_msg.content),
                })
                self._save_session(self._messages[-1])

                # 若无工具调用，回合结束
                if not tool_uses:
                    break
                # 调用工具,如有
                tool_results = []
                for tool_use in tool_uses:
                    if self._aborted:
                        raise AbortedError()
                    # 及时回显
                    yield ("tool_call", _get_block_name(tool_use), _get_block_input(tool_use))
                    # 执行工具并拿到结果
                    result: ToolResult = self._execute_tool(tool_use)
                    yield ("tool_result", _get_block_name(tool_use), _get_block_input(tool_use), result)
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": _get_block_id(tool_use),
                        "content": result.content,
                        "is_error": result.is_error,
                    })

                # 将工具结果作为 user 消息追加，继续对话循环
                self._messages.append({
                    "role": "user",
                    "content": _normalize_message_content(tool_results),
                })
                self._save_session(self._messages[-1])
            # end-while of conversation turn
        except AbortedError:
            # 中止时回滚消息到回合开始前的状态
            self.cancel_turn()
            raise

    def _execute_tool(self, tool_use:str) -> ToolResult:
        """
        执行单个工具调用并返回结果。
        工具调用是同步的，并没有使用线程池或异步执行，因为我们需要在工具执行前后进行权限检查和成本追踪，并且工具本身可能涉及文件 I/O 等操作，异步化可能增加复杂度。

        处理流程：
        1. 查找工具是否存在
        2. 检查权限
        3. 对写入工具（Edit/Write）记录文件修改前的快照
        4. 执行工具
        5. 计算行变更数并追踪

        Args:
            tool_use: 工具调用块，包含 name、input 等信息

        Returns:
            ToolResult 实例，包含执行结果或错误信息

        Example:
            >>> result = engine._execute_tool(tool_use_block)
            >>> result.is_error
            False
        """
        tool_name = _get_block_name(tool_use)
        tool_input = _get_block_input(tool_use)
        tool: Tool | None = self._tool_dict.get(tool_name)
        if tool is None:
            return ToolResult(content=f"Unknown tool: {tool_name}", is_error=True)

        # 权限检查：被拒绝则直接返回错误
        if self._permissions.check(tool, tool_input) == "deny":
            return ToolResult(content="Permission denied.", is_error=True)

        try:
            # Snapshot file for diff if it's a write tool we want to track
            old_lines: list[str] | None = None
            if self._cost_tracker and tool_name in ("Edit", "Write"):
                fp = tool_input.get("file_path", "")
                try:
                    from pathlib import Path
                    p = Path(fp)
                    # 记录修改前的文件内容行数，用于计算变更行数
                    old_lines = p.read_text().splitlines() if p.exists() else []
                except Exception:
                    old_lines = None

            # NOTE: MAIN 执行真正的工具调用
            result: ToolResult = tool.execute(**tool_input)

            # Track line changes for Edit/Write
            if self._cost_tracker and old_lines is not None and not result.is_error:
                fp = tool_input.get("file_path", "")
                try:
                    from pathlib import Path
                    new_lines = Path(fp).read_text().splitlines()
                    # 简单统计新增/删除行数
                    added = max(len(new_lines) - len(old_lines), 0)
                    removed = max(len(old_lines) - len(new_lines), 0)
                    self._cost_tracker.add_lines_changed(added, removed)
                except Exception:
                    pass

            return result
        except Exception as e:
            return ToolResult(content=f"Tool error: {e}", is_error=True)


def _get_block_type(block: Any) -> str | None:
    """
    获取内容块的类型字段。

    Args:
        block: 内容块，可能是 dict 或 SDK 对象

    Returns:
        类型字符串，如 "text"、"tool_use" 等；无类型则返回 None

    Example:
        >>> _block_type({"type": "text", "text": "hi"})
        "text"
    """
    if isinstance(block, dict):
        return block.get("type")
    return getattr(block, "type", None)


def _get_block_name(block: Any) -> str:
    """
    获取工具调用块的工具名称。

    Args:
        block: 工具调用块

    Returns:
        工具名称字符串

    Example:
        >>> _block_name({"type": "tool_use", "name": "Bash"})
        "Bash"
    """
    if isinstance(block, dict):
        return str(block.get("name", ""))
    return str(getattr(block, "name", ""))


def _get_block_id(block: Any) -> str:
    """
    获取工具调用块的唯一 ID。

    Args:
        block: 工具调用块

    Returns:
        工具调用 ID 字符串

    Example:
        >>> _block_id({"type": "tool_use", "id": "toolu_123"})
        "toolu_123"
    """
    if isinstance(block, dict):
        return str(block.get("id", ""))
    return str(getattr(block, "id", ""))

def _get_block_input(block: Any) -> dict[str, Any]:
    """
    获取block的input

    Args:
        block: 工具调用块，可能是 dict 或 SDK 对象

    Returns:
        工具调用的输入参数字典，若不是字典则返回空字典

    Example:
        >>> _block_input({"type": "tool_use", "input": {"command": "ls"}})
        {"command": "ls"}
    """
    if isinstance(block, dict):
        value = block.get("input", {})
    else:
        value = getattr(block, "input", {})
    # 确保返回值一定是字典类型
    return value if isinstance(value, dict) else {}
