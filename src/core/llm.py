"""
LLM 客户端模块：封装对 Anthropic 和 OpenAI 兼容 API 的统一调用接口。

本模块提供：
- LLMClient: 统一的 LLM 客户端，支持 Anthropic 和 OpenAI 两种提供商
- _AnthropicStream / _OpenAIStream: 流式响应适配器
- 消息格式转换工具函数（Anthropic <-> OpenAI）
- Token 用量追踪数据结构

典型用法:
    client = LLMClient(provider="openai", api_key="sk-xxx", base_url="https://...")
    with client.stream_messages(model="deepseek-v3.2", ...) as stream:
        for text in stream.text_stream:
            print(text, end="")
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterator, Union

import anthropic
import httpx

from dotenv import load_dotenv
import os

# 从 .env 文件加载环境变量
load_dotenv(dotenv_path="../../.env")
API_KEY = os.getenv("API_KEY", "")
BASE_URL = os.getenv("API_BASE_URL", "")
print(API_KEY)
print(BASE_URL)
#provider_model = "deepseek#deepseek-v4-flash"
provider_model = "tongyi#deepseek-v3.2"
# 解析 "provider#model" 格式的配置字符串
default_provider, default_model = provider_model.split("#")

_OPENAI_IMPORT_ERROR: Exception | None = None

try:
    from openai import OpenAI
    import openai
except Exception as exc:  # pragma: no cover - exercised in tests via stubs
    OpenAI = None  # type: ignore[assignment]
    openai = None  # type: ignore[assignment]
    _OPENAI_IMPORT_ERROR = exc


ProviderName = str

_ANTHROPIC_PROVIDER = "anthropic"
_OPENAI_PROVIDER = "openai"
_VALID_PROVIDERS = {_ANTHROPIC_PROVIDER, _OPENAI_PROVIDER}


@dataclass
class LLMUsage:
    """
    LLM 调用的 Token 用量统计数据。

    Attributes:
        input_tokens: 输入 token 数
        output_tokens: 输出 token 数
        cache_read_input_tokens: 从缓存读取的输入 token 数（Anthropic 特有）
        cache_creation_input_tokens: 创建缓存的输入 token 数（Anthropic 特有）

    Example:
        >>> usage = LLMUsage(input_tokens=100, output_tokens=50)
        >>> usage.input_tokens
        100
    """
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


@dataclass
class LLMMessage:
    """
    LLM 响应消息，包含内容块列表和可选的用量信息。

    Attributes:
        content: 内容块列表，每个块是一个字典（如 text 块、tool_use 块）
        usage: Token 用量统计，可能为 None

    Example:
        >>> msg = LLMMessage(content=[{"type": "text", "text": "hello"}])
        >>> msg.content[0]["text"]
        "hello"
    """
    content: list[dict[str, Any]]
    usage: LLMUsage | None = None


def validate_provider(provider: str | None) -> ProviderName:
    """
    验证并标准化 LLM 提供商名称。

    Args:
        provider: 提供商名称字符串，为 None 时默认使用 anthropic

    Returns:
        标准化后的小写提供商名称

    Raises:
        ValueError: 当提供商名称不在支持列表中时

    Example:
        >>> validate_provider("OpenAI")
        "openai"
        >>> validate_provider(None)
        "anthropic"
    """
    normalized = (provider or _ANTHROPIC_PROVIDER).strip().lower()
    if normalized not in _VALID_PROVIDERS:
        raise ValueError(f"Unsupported provider: {provider}")
    return normalized


def default_model_for_provider(provider: str) -> str:
    """
    获取指定提供商的默认模型名称。

    Args:
        provider: 提供商名称

    Returns:
        默认模型名称字符串

    Example:
        >>> default_model_for_provider("openai")
        "deepseek-v3.2"
        >>> default_model_for_provider("anthropic")
        "claude-sonnet-4-20250514"
    """
    provider = validate_provider(provider)
    if provider == _OPENAI_PROVIDER:
        #return "gpt-4.1-mini"
        #return "deepseek-v3.2"
        # deepseek#deepseek-v4-flash
        return default_model
    return "claude-sonnet-4-20250514"


def default_companion_model(provider: str, model: str) -> str:
    """
    获取默认的伴侣模型（用于辅助任务如摘要等）。

    Args:
        provider: 提供商名称
        model: 当前主模型名称

    Returns:
        伴侣模型名称

    Example:
        >>> default_companion_model("openai", "deepseek-v3.2")
        "deepseek-v3.2"
        >>> default_companion_model("anthropic", "claude-sonnet-4")
        "claude-haiku-4-5-20251001"
    """
    provider = validate_provider(provider)
    if provider == _OPENAI_PROVIDER:
        # OpenAI 提供商直接使用当前模型作为伴侣模型
        return model
    return "claude-haiku-4-5-20251001"


def default_max_tokens_for_provider(provider: str) -> int:
    """
    获取指定提供商的默认最大输出 token 数。

    Args:
        provider: 提供商名称

    Returns:
        默认最大 token 数

    Example:
        >>> default_max_tokens_for_provider("openai")
        8192
        >>> default_max_tokens_for_provider("anthropic")
        32000
    """
    provider = validate_provider(provider)
    if provider == _OPENAI_PROVIDER:
        return 8192
    return 32000


def supports_reasoning_effort(provider: str, model: str) -> bool:
    """
    判断指定模型是否支持 reasoning_effort 参数。

    目前仅 OpenAI 的 gpt-5、o1、o3、o4 系列模型支持此参数。

    Args:
        provider: 提供商名称
        model: 模型名称

    Returns:
        True 表示支持，False 表示不支持

    Example:
        >>> supports_reasoning_effort("openai", "o3-mini")
        True
        >>> supports_reasoning_effort("openai", "gpt-4o")
        False
    """
    provider = validate_provider(provider)
    if provider != _OPENAI_PROVIDER:
        return False
    lowered = model.lower()
    return lowered.startswith(("gpt-5", "o1", "o3", "o4"))


class LLMClient:
    """
    统一的 LLM 客户端，支持 Anthropic 和 OpenAI 两种提供商。

    该类封装了与不同 LLM 提供商的交互细节，对外提供统一的接口：
    - create_message: 同步调用获取完整响应
    - stream_messages: 流式调用获取逐块响应
    - 错误类型判断方法

    Example:
        >>> client = LLMClient(provider="openai")
        >>> msg = client.create_message(model="deepseek-v3.2", max_tokens=1000,
        ...     messages=[{"role": "user", "content": "你好"}])
    """

    def __init__(
        self,
        provider: str = _ANTHROPIC_PROVIDER,
        api_key: str | None = None,
        base_url: str | None = None,
    ):
        """
        初始化 LLM 客户端。

        Args:
            provider: LLM 提供商 ("anthropic" 或 "openai")
            api_key: API 密钥
            base_url: API 基础 URL

        Raises:
            ValueError: 当使用 OpenAI 但未安装 openai 包时

        Example:
            >>> client = LLMClient(provider="openai", api_key="sk-xxx")
        """
        self.provider = validate_provider(provider)
        self._api_key = api_key
        self._base_url = base_url
        if self.provider == _OPENAI_PROVIDER:
            if OpenAI is None:
                message = "OpenAI support requires the `openai` package to be installed."
                if _OPENAI_IMPORT_ERROR is not None:
                    message += f" Import failed: {_OPENAI_IMPORT_ERROR}"
                raise ValueError(message)
            #self._client = OpenAI(api_key=api_key, base_url=base_url)
            # 我的主要修改
            api_key=API_KEY
            base_url=BASE_URL
            # 设置自定义请求头，包括模型提供商标识等
            default_headers = {
                        "Authorization": f"Bearer {api_key}",
                        "X-Model-Provider-Id": default_provider,
                        "X-Model-Request-Id": "1234",
                        "Content-Type": "application/json"
            }
            self._client = OpenAI(api_key=api_key, base_url=base_url, default_headers=default_headers)
        else:
            self._client = anthropic.Anthropic(api_key=api_key, base_url=base_url)

    def create_message(
        self,
        *,
        model: str,
        max_tokens: int,
        messages: list[dict[str, Any]],
        system: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        effort: str | None = None,
    ) -> LLMMessage:
        """
        同步调用 LLM 获取完整响应消息。

        根据提供商自动选择对应的 API 调用方式。

        Args:
            model: 模型名称
            max_tokens: 最大输出 token 数
            messages: 对话消息列表
            system: 系统提示词
            tools: 可用工具的 schema 列表
            effort: 推理努力程度（仅部分模型支持）

        Returns:
            LLMMessage 实例，包含响应内容和用量信息

        Example:
            >>> msg = client.create_message(
            ...     model="deepseek-v3.2",
            ...     max_tokens=1000,
            ...     messages=[{"role": "user", "content": "你好"}],
            ... )
        """
        if self.provider == _OPENAI_PROVIDER:
            return self._openai_create_message(
                model=model,
                max_tokens=max_tokens,
                messages=messages,
                system=system,
                tools=tools,
                effort=effort,
            )
        return self._anthropic_create_message(
            model=model,
            max_tokens=max_tokens,
            messages=messages,
            system=system,
            tools=tools,
        )

    def stream_messages(
        self,
        *,
        model: str,
        max_tokens: int,
        messages: list[dict[str, Any]],
        system: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        effort: str | None = None,
    ):
        """
        创建流式响应上下文管理器，支持逐块读取文本。

        Args:
            model: 模型名称
            max_tokens: 最大输出 token 数
            messages: 对话消息列表
            system: 系统提示词
            tools: 可用工具的 schema 列表
            effort: 推理努力程度

        Returns:
            流式响应对象（_OpenAIStream 或 _AnthropicStream），支持 with 语句

        Example:
            >>> with client.stream_messages(model="deepseek-v3.2", ...) as stream:
            ...     for text in stream.text_stream:
            ...         print(text, end="")
        """
        if self.provider == _OPENAI_PROVIDER:
            return _OpenAIStream(
                client=self._client,
                model=model,
                max_tokens=max_tokens,
                messages=messages,
                system=system,
                tools=tools or [],
                effort=effort,
            )
        return _AnthropicStream(
            client=self._client,
            model=model,
            max_tokens=max_tokens,
            messages=messages,
            system=system,
            tools=tools or [],
        )

    def is_authentication_error(self, exc: Exception) -> bool:
        """
        判断异常是否为认证错误。

        Args:
            exc: 捕获的异常

        Returns:
            True 表示是认证错误

        Example:
            >>> client.is_authentication_error(some_exception)
            False
        """
        if self.provider == _OPENAI_PROVIDER:
            return openai is not None and isinstance(exc, openai.AuthenticationError)
        return isinstance(exc, anthropic.AuthenticationError)

    def is_retryable_error(self, exc: Exception) -> bool:
        """
        判断异常是否为可重试的临时性错误。

        包括速率限制、连接错误、服务端内部错误等。

        Args:
            exc: 捕获的异常

        Returns:
            True 表示可以重试

        Example:
            >>> client.is_retryable_error(rate_limit_error)
            True
        """
        # httpx 层面的网络错误对所有提供商都可重试
        if isinstance(exc, (httpx.RemoteProtocolError, httpx.ReadError, httpx.ConnectError)): # 等价于isinstance(exc, A) or isinstance(exc, B) or isinstance(exc, C)
            return True
        if self.provider == _OPENAI_PROVIDER:
            return openai is not None and isinstance(
                exc,
                (
                    openai.RateLimitError,
                    openai.APIConnectionError,
                    openai.InternalServerError,
                ),
            )
        return isinstance(
            exc,
            (
                anthropic.RateLimitError,
                anthropic.APIConnectionError,
                anthropic.InternalServerError,
            ),
        )

    def is_api_error(self, exc: Exception) -> bool:
        """
        判断异常是否为 API 错误（包括不可重试的）。

        Args:
            exc: 捕获的异常

        Returns:
            True 表示是 API 错误

        Example:
            >>> client.is_api_error(bad_request_error)
            True
        """
        if self.provider == _OPENAI_PROVIDER:
            return openai is not None and isinstance(exc, openai.APIError)
        return isinstance(exc, anthropic.APIError)

    @staticmethod
    def error_message(exc: Exception) -> str:
        """
        从异常中提取用户友好的错误信息。

        Args:
            exc: 捕获的异常

        Returns:
            错误信息字符串

        Example:
            >>> LLMClient.error_message(ValueError("bad input"))
            "bad input"
        """
        return str(getattr(exc, "message", None) or exc)

    def _anthropic_create_message(
        self,
        *,
        model: str,
        max_tokens: int,
        messages: list[dict[str, Any]],
        system: str | None,
        tools: list[dict[str, Any]] | None,
    ) -> LLMMessage:
        """
        调用 Anthropic Messages API 获取响应。

        Args:
            model: Anthropic 模型名称
            max_tokens: 最大输出 token 数
            messages: 对话消息列表
            system: 系统提示词
            tools: 工具 schema 列表

        Returns:
            标准化后的 LLMMessage

        Example:
            >>> msg = client._anthropic_create_message(
            ...     model="claude-sonnet-4", max_tokens=4096,
            ...     messages=[...], system="你是助手", tools=None)
        """
        kwargs: dict[str, Any] = dict(
            model=model,
            max_tokens=max_tokens,
            messages=messages,
        )
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = tools
        response = self._client.messages.create(**kwargs)
        usage = _usage_from_anthropic(getattr(response, "usage", None))
        return LLMMessage(
            content=_normalize_anthropic_content(getattr(response, "content", [])),
            usage=usage,
        )

    def _openai_create_message(
        self,
        *,
        model: str,
        max_tokens: int,
        messages: list[dict[str, Any]],
        system: str | None,
        tools: list[dict[str, Any]] | None,
        effort: str | None,
    ) -> LLMMessage:
        """
        调用 OpenAI Chat Completions API 获取响应。

        Args:
            model: OpenAI 兼容模型名称
            max_tokens: 最大输出 token 数
            messages: 对话消息列表
            system: 系统提示词
            tools: 工具 schema 列表
            effort: 推理努力程度

        Returns:
            标准化后的 LLMMessage

        Example:
            >>> msg = client._openai_create_message(
            ...     model="deepseek-v3.2", max_tokens=4096,
            ...     messages=[...], system="你是助手", tools=None, effort=None)
        """
        params = _build_openai_request(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=messages,
            tools=tools or [],
            effort=effort,
            stream=False,
        )
        response = self._client.chat.completions.create(**params)
        # 取第一个 choice 的 message
        choice = response.choices[0].message if response.choices else None
        usage = _get_usage_from_openai(getattr(response, "usage", None))
        return LLMMessage(
            content=_normalize_openai_message(choice),
            usage=usage,
        )


class _AnthropicStream:
    """
    Anthropic 流式响应适配器。

    封装 Anthropic SDK 的 messages.stream() 调用，
    提供统一的上下文管理器接口和 text_stream 迭代器。

    Example:
        >>> with _AnthropicStream(client=..., model=..., ...) as stream:
        ...     for text in stream.text_stream:
        ...         print(text, end="")
        ...     final = stream.get_final_message()
    """

    def __init__(
        self,
        *,
        client: LLMClient|None,
        model: str,
        max_tokens: int,
        messages: list[dict[str, Any]],
        system: str | None,
        tools: list[dict[str, Any]],
    ):
        """
        初始化 Anthropic 流式请求。

        Args:
            client: Anthropic 客户端实例
            model: 模型名称
            max_tokens: 最大输出 token 数
            messages: 对话消息列表
            system: 系统提示词
            tools: 工具 schema 列表
        """
        self._raw = client.messages.stream(
            model=model,
            max_tokens=max_tokens,
            system=system,
            tools=tools,
            messages=messages,
        )
        self._ctx:Union[anthropic.MessageStreamManager, None] = None
        self.text_stream: Iterator[str] = iter(())

    def __enter__(self):
        """进入上下文管理器，启动流式连接。"""
        """
        本质上 MessageStreamManager 只是管理生命周期的壳，__enter__() 真正建立连接并返回可迭代的 MessageStream。
        它有以下几个重要属性和方法：
        text_stream：一个逐片段 yield 文本的迭代器（第 606 行用到）
        get_final_message()：流结束后获取完整消息
        内部处理 SSE 事件解析、usage 统计等
        """
        self._ctx = self._raw.__enter__() # 返回的是 Anthropic SDK 中的 MessageStreamManager（一个上下文管理器）
        self.text_stream = iter(self._ctx.text_stream)
        return self

    def __exit__(self, exc_type, exc, tb):
        """退出上下文管理器，关闭流式连接。"""
        return self._raw.__exit__(exc_type, exc, tb)

    def close(self) -> None:
        """
        强制关闭流式连接。

        用于中止操作时立即释放网络资源。
        """
        if self._ctx is not None and hasattr(self._ctx, "close"):
            self._ctx.close()

    def get_final_message(self) -> LLMMessage:
        """
        获取流式响应结束后的完整消息。

        Returns:
            标准化后的 LLMMessage，包含完整内容和用量统计

        Example:
            >>> final = stream.get_final_message()
            >>> final.content
            [{"type": "text", "text": "..."}]
        """
        final = self._ctx.get_final_message()
        return LLMMessage(
            content=_normalize_anthropic_content(getattr(final, "content", [])),
            usage=_usage_from_anthropic(getattr(final, "usage", None)),
        )


class _OpenAIStream:
    """
    OpenAI 流式响应适配器。

    封装 OpenAI SDK 的流式 chat completions 调用，
    将 SSE chunk 转换为统一的 text_stream 迭代器，
    并在流结束后组装完整的工具调用信息。

    Example:
        >>> with _OpenAIStream(client=..., model=..., ...) as stream:
        ...     for text in stream.text_stream:
        ...         print(text, end="")
        ...     final = stream.get_final_message()
    """

    def __init__(
        self,
        *,
        client: Any,
        model: str,
        max_tokens: int,
        messages: list[dict[str, Any]],
        system: str | None,
        tools: list[dict[str, Any]],
        effort: str | None,
    ):
        """
        初始化 OpenAI 流式请求参数。

        Args:
            client: OpenAI 客户端实例
            model: 模型名称
            max_tokens: 最大输出 token 数
            messages: 对话消息列表
            system: 系统提示词
            tools: 工具 schema 列表
            effort: 推理努力程度
        """
        self._client = client
        self._params = _build_openai_request(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=messages,
            tools=tools,
            effort=effort,
            stream=True,
        )
        self._stream = None
        self._text_parts: list[str] = []
        # 存储流式接收的工具调用片段，按 index 分组
        self._index_to_tool_calls: dict[int, dict[str, Any]] = {}
        self._usage: LLMUsage | None = None
        self.text_stream: Iterator[str] = iter(())

    def __enter__(self):
        """with 进入上下文管理器，发起流式请求。"""
        self._stream = self._client.chat.completions.create(**self._params)
        self.text_stream = self._iter_text()
        return self

    def __exit__(self, exc_type, exc, tb):
        """with 退出上下文管理器，关闭流。"""
        self.close()
        return False

    def close(self) -> None:
        """
        强制关闭流式连接。

        用于中止操作时立即释放网络资源。
        """
        if self._stream is not None and hasattr(self._stream, "close"):
            self._stream.close()

    def _iter_text(self) -> Iterator[str]:
        """
        从 SSE chunk 流中提取文本和工具调用信息, 仅用于显式。

        逐 chunk 解析 OpenAI 的流式响应，将文本内容即时 yield，
        同时在内部累积工具调用的参数片段。

        流式响应的分片粒度取决于服务端的 token 生成和网络传输，不保证按单词或语义边界切分。
        例如 "Hello world" 可能被切成：


        chunk 1: delta.content = "Hel"
        chunk 2: delta.content = "lo wor"
        chunk 3: delta.content = "ld"
        但这对当前代码没有影响，因为：

        文本内容：只是 append 到 self._text_parts 列表，最后在 get_final_message() 中 "".join(self._text_parts) 拼接成完整字符串
        tool_calls 的 arguments：同样是 entry["arguments"] += arguments 逐片拼接，最终一次性 json.loads
        所以流式处理中唯一实时消费的是第 740 行 yield content——这用于逐字打印到终端，分片到哪就打印到哪，
        用户看到的是"逐字蹦出"的效果，单词被拆开打印在视觉上无感。

        Yields:
            每个 chunk 中的文本内容片段

        Example:
            >>> for text in stream._iter_text():
            ...     print(text, end="")
        """
        for chunk in self._stream:
            # 部分 chunk 可能携带 usage 信息（如设置了 stream_options）
            usage = getattr(chunk, "usage", None)
            if usage is not None:
                self._usage = _get_usage_from_openai(usage)

            """
            这是 OpenAI 流式 vs 非流式响应结构的区别：

            非流式响应中，完整消息在 choice.message 里：
            {
                "choices": [{
                    "message": {
                    "content": "完整文本",
                    "tool_calls": [{"id": "...", "function": {...}}]
                    }
                }]
            }

            流式响应中，每个 chunk 是增量片段，放在 choice.delta 里：
            {
                "choices": [{
                    "delta": {
                        "content": "文本片段",
                        "tool_calls": [{"index": 0, "function": {"arguments": "片段"}}]
                    }
                }]
            }
            delta 的含义就是"增量"——每个 chunk 只携带相对上一个 chunk 新增的部分。
            这是 OpenAI SSE 流式协议的设计：用 message 表示完整消息，用 delta 表示流式增量。
            所以在流式模式下，content 和 tool_calls 都必须从 delta 中提取。

            生成器暂停时，所有局部变量都保持冻结状态。
            yield 暂停的是整个函数的执行帧（frame），包括所有局部变量 chunk、choice、delta都原封不动地保留在栈帧中。
            恢复时从 yield 下一行继续，用的还是同一个 delta。

            完整的一次循环迭代：
            for chunk in self._stream:          # 取到 chunk_A
                for choice in chunk.choices:     # 取到 choice_A
                    delta = choice.delta         # delta_A

                    if content:
                        yield content            # ← 暂停，delta_A 冻结在栈帧中

                    # ← 恢复后，delta 仍然是 delta_A
                    for tool_call in delta.tool_calls:  # 处理的是同一个 delta_A 的 tool_calls
                        ...

                # choice 循环结束，回到外层
            # chunk 循环的下一次迭代才会取 chunk_B
            因此，chunk 变成下一个，只发生在外层 for chunk in self._stream 进入下一次迭代时——那要等当前 chunk 的所有处理
            （包括 yield 恢复后的 tool_call 部分）都执行完。            
            """

            # 注意：每个chunk本身肯定为合法的json,而非一个截断的非法json
            for choice in _get_value(chunk, "choices", []) or []: # 不仅只取choice[0]
                delta = _get_value(choice, "delta", {}) or {}
                content = _get_value(delta, "content")
                if content:
                    self._text_parts.append(content)
                    yield content

                # 处理流式工具调用片段
                """
                OpenAI 流式响应中，一个 tool_call 一定会被拆分到多个 chunk 里传输。典型的分片模式：

                chunk 1: {"tool_calls": [{"index": 0, "id": "call_Read_1234", "function": {"name": "Read", "arguments": ""}}]}
                chunk 2: {"tool_calls": [{"index": 0, "function": {"arguments": "{\"file"}}]}
                chunk 3: {"tool_calls": [{"index": 0, "function": {"arguments": "_path\":"}}]}
                chunk 4: {"tool_calls": [{"index": 0, "function": {"arguments": " \"/tmp/a\"}"}}]}
                代码通过以下机制处理分片拼接：
                1. 按 index 建立累积字典（第 745 行）：self._tool_calls.setdefault(index, {...}) 为每个工具调用创建一个条目
                2. id 和 name 只在首个 chunk 出现，后续 chunk 这些字段为空，所以用 if tool_id: / if name: 只在有值时赋值（第 751、755 行）
                3. arguments 逐片追加（第 760 行）：entry["arguments"] += arguments，把分散在多个 chunk 里的 JSON 字符串片段拼成完整 JSON

                最终在 get_final_message() 中，才对拼接完成的 arguments 做一次性的 json.loads 解析，组装为完整的 tool_use 块。
                """
                for tool_call in _get_value(delta, "tool_calls", []) or []:
                    index = int(_get_value(tool_call, "index", 0) or 0)
                    # 为每个 index 创建累积条目, 为后续提取tool_call准备
                    entry = self._index_to_tool_calls.setdefault(index, { "id": "", "name": "", "arguments": "", })
                    tool_id = _get_value(tool_call, "id")
                    if tool_id:
                        entry["id"] = tool_id
                    function = _get_value(tool_call, "function", {}) or {}
                    name = _get_value(function, "name")
                    if name:
                        entry["name"] = name
                    arguments = _get_value(function, "arguments")
                    if arguments:
                        # 参数是分块传输的 JSON 字符串，需要拼接
                        entry["arguments"] += arguments
                # end of tool_call
            # end of choice 
        # end of chunk

    def get_final_message(self) -> LLMMessage:
        """
        将累积的流式数据_text_parts 组装为完整的 LLMMessage。

        将流式文本片段拼接为完整文本块，将工具调用参数解析为字典。

        Returns:
            包含完整文本和工具调用的 LLMMessage

        Example:
            >>> final = stream.get_final_message()
            >>> final.content
            [{"type": "text", "text": "..."}, {"type": "tool_use", ...}]
        """
        content: list[dict[str, Any]] = []
        text = "".join(self._text_parts)
        if text:
            content.append({"type": "text", "text": text})

        # 按 index 顺序处理所有工具调用
        for index in sorted(self._index_to_tool_calls):
            tool_call = self._index_to_tool_calls[index]
            raw_args = tool_call.get("arguments", "").strip()
            parsed_args: Any = {}
            if raw_args:
                try:
                    parsed_args = json.loads(raw_args)
                except json.JSONDecodeError:
                    # JSON 解析失败时使用空字典
                    parsed_args = {}
            content.append({
                "type": "tool_use",
                "id": tool_call.get("id", ""),
                "name": tool_call.get("name", ""),
                "input": parsed_args if isinstance(parsed_args, dict) else {},
            })
        return LLMMessage(content=content, usage=self._usage)


def _normalize_anthropic_content(content: Any) -> list[dict[str, Any]]:
    """
    标准化 Anthropic SDK 返回的内容块列表。

    Args:
        content: Anthropic 响应中的 content 字段

    Returns:
        标准化后的字典列表

    Example:
        >>> _normalize_anthropic_content([text_block, tool_block])
        [{"type": "text", "text": "..."}, {"type": "tool_use", ...}]
    """
    blocks: list[dict[str, Any]] = []
    for block in content or []:
        normalized = _normalize_anthropic_block(block)
        if normalized is not None:
            blocks.append(normalized)
    return blocks


def _normalize_anthropic_block(block: Any) -> dict[str, Any] | None:
    """
    将单个 Anthropic 内容块标准化为纯字典。

    Args:
        block: Anthropic SDK 的内容块对象或字典

    Returns:
        标准化的字典，若无法识别则返回 None

    Example:
        >>> _normalize_anthropic_block(TextBlock(type="text", text="hi"))
        {"type": "text", "text": "hi"}
    """
    block_type = _get_value(block, "type")
    if block_type == "text":
        return {"type": "text", "text": _get_value(block, "text", "")}
    if block_type == "tool_use":
        return {
            "type": "tool_use",
            "id": _get_value(block, "id", ""),
            "name": _get_value(block, "name", ""),
            "input": _get_value(block, "input", {}) or {},
        }
    if block_type == "tool_result":
        normalized = {
            "type": "tool_result",
            "tool_use_id": _get_value(block, "tool_use_id", ""),
            "content": _get_value(block, "content", ""),
        }
        is_error = _get_value(block, "is_error")
        if is_error is not None:
            normalized["is_error"] = bool(is_error)
        return normalized
    if block_type == "image":
        return {
            "type": "image",
            "source": _get_value(block, "source", {}),
        }
    # 尝试将未知类型转为字典
    if isinstance(block, dict):
        return dict(block)
    if hasattr(block, "model_dump"):
        return block.model_dump()
    return None


def _normalize_openai_message(message: Any) -> list[dict[str, Any]]:
    """
    将 OpenAI 的 ChatCompletion message 转换为统一的内容块格式。

    将 OpenAI 的 content + tool_calls 格式转换为
    Anthropic 风格的 [text_block, tool_use_block, ...] 格式。

    Args:
        message: OpenAI 响应中的 message 对象

    Returns:
        统一格式的内容块列表

    Example:
        >>> _normalize_openai_message(choice.message)
        [{"type": "text", "text": "..."}, {"type": "tool_use", ...}]
    """
    if message is None:
        return []
    content: list[dict[str, Any]] = []
    #reasoning = _get_value(message, "reasoning_content")
    # if reasoning:
    #     content.append({"type": "thinking", "thinking": reasoning})
    text = _extract_openai_text(_get_value(message, "content"))
    if text:
        content.append({"type": "text", "text": text})
    # 处理工具调用
    """
    OpenAI API 响应中 message.tool_calls 的典型结构：
    {
    "role": "assistant",
    "content": null,
    "tool_calls": [
        {
        "id": "call_abc123",
        "type": "function",
        "function": {
            "name": "Read",
            "arguments": "{\"file_path\": \"/home/user/main.py\", \"offset\": 0, \"limit\": 50}"
        }
        },
        {
        "id": "call_def456",
        "type": "function",
        "function": {
            "name": "Bash",
            "arguments": "{\"command\": \"ls -la\"}"
        }
        }
    ]
    }

    关键点：
        id：工具调用的唯一标识，用于后续返回 tool result 时关联
        function.name：工具名称
        function.arguments：JSON 字符串（不是对象），所以代码中需要 json.loads(arguments) 解析

    最终被转为统一格式 {"type": "tool_use", "id": "...", "name": "...", "input": {...}}，与 Anthropic 原生格式对齐
    """
    for tool_call in _get_value(message, "tool_calls", []) or []:
        arguments = _get_value(_get_value(tool_call, "function", {}) or {}, "arguments", "") or ""
        parsed_args: Any = {}
        if arguments:
            try:
                parsed_args = json.loads(arguments)
            except json.JSONDecodeError:
                parsed_args = {}
        content.append({
            "type": "tool_use",
            "id": _get_value(tool_call, "id", ""),
            "name": _get_value(_get_value(tool_call, "function", {}) or {}, "name", ""),
            "input": parsed_args if isinstance(parsed_args, dict) else {},
        })
    return content


def _extract_openai_text(content: Any) -> str:
    """
    从 OpenAI 消息的 content 字段中提取纯文本, 注意：此处并不提取think的内容

    content 可能是纯字符串、None 或内容块数组（多模态场景）。

    Args:
        content: OpenAI 消息的 content 字段

    Returns:
        提取的文本字符串

    Example:
        >>> _extract_openai_text("hello")
        "hello"
        >>> _extract_openai_text([{"type": "text", "text": "hi"}])
        "hi"
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    # 多模态 content 数组格式
    parts: list[str] = []
    for item in content:
        item_type = _get_value(item, "type")
        if item_type == "text":
            text = _get_value(item, "text")
            if isinstance(text, str):
                parts.append(text)
            elif isinstance(text, dict):
                parts.append(str(text.get("value", "")))
    return "".join(parts)


def _usage_from_anthropic(usage: Any) -> LLMUsage | None:
    """
    从 Anthropic 响应中提取 Token 用量信息。

    Args:
        usage: Anthropic 响应的 usage 对象

    Returns:
        LLMUsage 实例，若 usage 为 None 则返回 None

    Example:
        >>> _usage_from_anthropic(response.usage)
        LLMUsage(input_tokens=100, output_tokens=50, ...)
    """
    if usage is None:
        return None
    return LLMUsage(
        input_tokens=int(_get_value(usage, "input_tokens", 0) or 0),
        output_tokens=int(_get_value(usage, "output_tokens", 0) or 0),
        cache_read_input_tokens=int(_get_value(usage, "cache_read_input_tokens", 0) or 0),
        cache_creation_input_tokens=int(_get_value(usage, "cache_creation_input_tokens", 0) or 0),
    )


def _get_usage_from_openai(usage: Any) -> LLMUsage | None:
    """
    从 OpenAI 响应中提取 Token 用量信息。

    OpenAI 使用 prompt_tokens/completion_tokens 命名，
    此函数将其映射为统一的 input_tokens/output_tokens。

    Args:
        usage: OpenAI 响应的 usage 对象

    Returns:
        LLMUsage 实例，若 usage 为 None 则返回 None

    Example:
        >>> _usage_from_openai(response.usage)
        LLMUsage(input_tokens=100, output_tokens=50)
    """
    if usage is None:
        return None
    return LLMUsage(
        input_tokens=int(_get_value(usage, "prompt_tokens", 0) or 0),
        output_tokens=int(_get_value(usage, "completion_tokens", 0) or 0),
    )


def _build_openai_request(
    *,
    model: str,
    max_tokens: int,
    system: str | None,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    effort: str | None,
    stream: bool,
) -> dict[str, Any]:
    """
    构建 OpenAI Chat Completions API 的请求参数字典。

    将内部统一格式的参数转换为 OpenAI API 所需的格式，包括：
    - 消息格式转换（Anthropic 格式 -> OpenAI 格式）
    - 工具 schema 转换
    - reasoning_effort 参数处理

    Args:
        model: 模型名称
        max_tokens: 最大输出 token 数
        system: 系统提示词
        messages: Anthropic 格式的消息列表
        tools: Anthropic 格式的工具 schema 列表
        effort: 推理努力程度
        stream: 是否启用流式输出

    Returns:
        OpenAI API 请求参数字典

    Example:
        >>> params = _build_openai_request(
        ...     model="deepseek-v3.2", max_tokens=4096,
        ...     system="你是助手", messages=[...], tools=[], effort=None, stream=True)
    """
    params: dict[str, Any] = {
        "model": model,
        "messages": _to_openai_messages(system, messages),
        "max_tokens": max_tokens,
        "stream": stream,
    }
    if tools:
        params["tools"] = [_tool_schema_to_openai(tool) for tool in tools]
    # 仅当模型支持时才添加 reasoning_effort 参数
    if effort and supports_reasoning_effort(_OPENAI_PROVIDER, model):
        params["reasoning_effort"] = effort
    return params


def _to_openai_messages(system: str | None, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    将 Anthropic 格式的消息列表转换为 OpenAI 格式。

    主要转换：
    - system 提示词 -> system role 消息
    - user 消息中的 tool_result 块 -> tool role 消息
    - assistant 消息中的 tool_use 块 -> tool_calls 字段
    - 多模态内容块（如图片）的格式转换

    Args:
        system: 系统提示词
        messages: Anthropic 格式的消息列表

    Returns:
        OpenAI 格式的消息列表

    Example:
        >>> _to_openai_messages("你是助手", [{"role": "user", "content": "你好"}])
        [{"role": "system", "content": "你是助手"}, 
         {"role": "user", "content": "读取一下文件内容"},
         {"role": "assistant", "tool_calls": {"id":"FileRead_1234", "type":"function":{ "name":"FileRead", "arguments":{ "path":"/home/user/test.txt"}}}, "content": null},
         {"role": "tool", "tool_call_id": "FileRead_1234", "content": "file content here..."},
         ]

    --------------------------
    role: assistant + tool_calls — 模型发起工具调用（"我要调用 Read 函数"）

    {
        "role": "assistant",
        "content": null,
        "tool_calls": [{
            "id": "call_abc1234", # id的作用是关联工具调用和后续结果的桥梁，模型在 tool_calls 中指定 id，执行工具后系统用同样的 id 返回结果，模型根据这个 id 知道哪个工具调用得到了哪个结果
            "type": "function",
            "function": {"name": "Read", "arguments": "{\"file_path\": \"/tmp/a.py\"}"}
        }]
    }
    role: tool — 系统返回工具执行结果（"Read 的结果是..."）

    {
        "role": "tool",
        "tool_call_id": "call_abc1234",
        "content": "文件内容..."
    }
    完整的一轮工具调用对话：

    user:      "读一下 /tmp/a.py"
    assistant: tool_calls: [Read("/tmp/a.py")]     ← 模型决定调用工具
    tool:      tool_call_id=call_abc, "文件内容"    ← 执行结果回传给模型
    assistant: "这个文件的内容是..."                 ← 模型根据结果回复
    这段代码的作用是把内部统一的 Anthropic 格式（type: tool_use / type: tool_result 都放在 content 数组里）转换成 OpenAI 格式（用不同的 role 区分）。
    """
    out: list[dict[str, Any]] = []
    # 将 system prompt 转为 system 角色消息
    if system:
        out.append({"role": "system", "content": system})

    for message in messages:
        role = message.get("role")
        content = message.get("content", "")

        # 处理包含 tool_result 的 user 消息（工具执行结果）
        if role == "user" and isinstance(content, list):
            tool_results = [
                block for block in content
                if isinstance(block, dict) and block.get("type") == "tool_result"
            ]
            # 如果全部是 tool_result 块，转换为 tool 角色消息
            if tool_results and len(tool_results) == len(content):
                for block in tool_results:
                    out.append({
                        "role": "tool",
                        "tool_call_id": block.get("tool_use_id", ""),
                        "content": _tool_result_to_text(block.get("content", "")),
                    })
                continue

            # 非 tool_result 的多模态内容，转换格式
            out.append({
                "role": "user",
                "content": _user_content_blocks_to_openai(content),
            })
            continue

        # 处理包含 tool_use 的 assistant 消息
        if role == "assistant" and isinstance(content, list):
            text_parts: list[str] = []
            tool_calls: list[dict[str, Any]] = []
            for block in content:
                if not isinstance(block, dict):
                    continue
                block_type = block.get("type")
                if block_type == "text":
                    text_parts.append(block.get("text", ""))
                elif block_type == "tool_use":
                    # 将 Anthropic 的 tool_use 块转为 OpenAI 的 tool_calls 格式
                    tool_calls.append({
                        "id": block.get("id", ""),
                        "type": "function",
                        "function": {
                            "name": block.get("name", ""),
                            "arguments": json.dumps(block.get("input", {}), ensure_ascii=False),
                        },
                    })
            assistant_message: dict[str, Any] = {
                "role": "assistant",
                "content": "".join(text_parts) or None,
            }
            if tool_calls:
                assistant_message["tool_calls"] = tool_calls
            out.append(assistant_message)
            continue

        # 普通消息直接传递
        out.append({
            "role": role,
            "content": content,
        })

    return out


def _user_content_blocks_to_openai(content: list[Any]) -> list[dict[str, Any]]:
    """
    将 Anthropic 格式的用户内容块（含图片等）转换为 OpenAI 格式。

    Args:
        content: Anthropic 格式的内容块列表

    Returns:
        OpenAI 格式的内容部分列表

    Example:
        >>> _user_content_blocks_to_openai([{"type": "text", "text": "看图"}])
        [{"type": "text", "text": "看图"}]
    """
    parts: list[dict[str, Any]] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "text":
            parts.append({"type": "text", "text": block.get("text", "")})
        elif block_type == "image":
            # 将 Anthropic 的 base64 图片格式转为 OpenAI 的 image_url 格式
            source = block.get("source", {})
            media_type = source.get("media_type", "image/png")
            data = source.get("data", "")
            parts.append({
                "type": "image_url",
                "image_url": {"url": f"data:{media_type};base64,{data}"},
            })
    # 如果没有有效内容块，返回空文本块避免 API 报错
    if not parts:
        return [{"type": "text", "text": ""}]
    return parts


def _tool_schema_to_openai(tool: dict[str, Any]) -> dict[str, Any]:
    """
    将 Anthropic 格式的工具 schema 转换为 OpenAI 的 function calling 格式。

    Args:
        tool: Anthropic 格式的工具定义字典

    Returns:
        OpenAI 格式的工具定义字典

    Example:
        >>> _tool_schema_to_openai({"name": "Bash", "description": "...", "input_schema": {...}})
        {"type": "function", "function": {"name": "Bash", "description": "...", "parameters": {...}}}
    """
    return {
        "type": "function",
        "function": {
            "name": tool.get("name", ""),
            "description": tool.get("description", ""),
            "parameters": tool.get("input_schema", {}),
        },
    }


def _tool_result_to_text(content: Any) -> str:
    """
    将工具执行结果转换为纯文本字符串。

    Args:
        content: 工具结果内容，可能是字符串、None 或复杂对象

    Returns:
        文本形式的结果

    Example:
        >>> _tool_result_to_text("file content here")
        "file content here"
        >>> _tool_result_to_text({"key": "value"})
        '{"key": "value"}'
    """
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    return json.dumps(content, ensure_ascii=False)


def _get_value(obj: Any, key: str, default: Any = None) -> Any:
    """
    统一从 dict 或对象中获取属性值。

    兼容字典的 get() 和对象的 getattr() 两种访问方式。

    Args:
        obj: 目标对象或字典
        key: 属性名/键名
        default: 默认值

    Returns:
        属性值，若不存在则返回默认值

    Example:
        >>> _get_value({"name": "test"}, "name")
        "test"
        >>> _get_value(some_object, "name", "default")
        "default"
    """
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


if __name__ == "__main__":
    print(API_KEY)
    print(BASE_URL)
