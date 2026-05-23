"""
工具基类模块。

定义了所有工具的抽象基类 Tool 以及工具执行结果的数据类 ToolResult。
所有具体工具（如 BashTool、FileReadTool 等）都继承自 Tool 抽象基类，
并实现其定义的抽象方法。
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class ToolResult:
    """
    工具执行结果的数据类。

    封装工具执行后返回给调用者的内容及状态信息。

    Args:
        content: 返回内容, 可能会被截断
        is_error: 是否为错误结果，默认为 False

    Example:
        >>> result = ToolResult(content="命令执行成功", is_error=False)
        >>> result.is_error
        False
    """
    content: str # 返回内容, 可能会被截断
    is_error: bool = False


class Tool(ABC): # ABC = Abstract Base Class， 抽象基类
    """
    工具抽象基类。

    所有具体工具必须继承此类并实现以下抽象属性和方法：
    - name: 工具名称
    - description: 工具描述
    - input_schema: 输入参数的 JSON Schema
    - execute: 执行工具逻辑

    Example:
        >>> class MyTool(Tool):
        ...     name = "MyTool"
        ...     description = "示例工具"
        ...     input_schema = {"type": "object", "properties": {}}
        ...     def execute(self, **kwargs) -> ToolResult:
        ...         return ToolResult(content="done")
    """

    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    @abstractmethod
    def description(self) -> str: ...

    @property
    @abstractmethod
    def input_schema(self) -> dict: ...

    @abstractmethod
    def execute(self, **kwargs) -> ToolResult: ...

    def is_read_only(self) -> bool:
        """
        判断工具是否为只读工具。

        只读工具不会修改文件系统或产生副作用，默认返回 False。
        子类可重写此方法以标记为只读。

        Returns:
            布尔值，True 表示只读，False 表示可能有写操作

        Example:
            >>> tool = MyReadOnlyTool()
            >>> tool.is_read_only()
            True
        """
        return False

    def to_api_schema(self) -> dict:
        """
        将工具转换为 API 接口所需的 schema 字典格式。

        用于向 LLM 注册工具时提供工具的名称、描述和输入参数模式。

        Returns:
            包含 name、description、input_schema 的字典

        Example:
            >>> tool.to_api_schema()
            {"name": "MyTool", "description": "...", "input_schema": {...}}
        """
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
        }
