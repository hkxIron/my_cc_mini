"""
文件编辑工具模块。

提供 FileEditTool 类，用于对文件进行精确的字符串替换操作。
支持单次替换和全局替换两种模式，替换前会验证目标字符串的唯一性。
"""

from pathlib import Path
from .base import Tool, ToolResult


class FileEditTool(Tool):
    """
    文件精确编辑工具。

    通过精确字符串匹配来替换文件中的内容。默认要求 old_string 在文件中唯一匹配，
    若存在多处匹配则需要显式设置 replace_all=True 来替换全部，或提供更多上下文使其唯一。

    Example:
        >>> tool = FileEditTool()
        >>> result = tool.execute(
        ...     file_path="/path/to/file.py",
        ...     old_string="def old_name(",
        ...     new_string="def new_name("
        ... )
        >>> result.content
        'Successfully replaced 1 occurrence(s) in /path/to/file.py'
    """

    name = "Edit"
    description = (
        "Performs exact string replacement in a file. "
        "old_string must uniquely match — fails if 0 or 2+ occurrences found. "
        "Set replace_all=true to replace every occurrence."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "file_path": {"type": "string", "description": "Absolute path to file"},
            "old_string": {"type": "string", "description": "Exact string to replace"},
            "new_string": {"type": "string", "description": "Replacement string"},
            "replace_all": {"type": "boolean", "description": "Replace all occurrences", "default": False},
        },
        "required": ["file_path", "old_string", "new_string"],
    }

    def execute(self, file_path: str, old_string: str, new_string: str,
                replace_all: bool = False) -> ToolResult:
        """
        对指定文件执行字符串替换。

        Args:
            file_path: 文件的绝对路径
            old_string: 要被替换的精确字符串
            new_string: 替换后的新字符串
            replace_all: 是否替换所有匹配项，默认 False（仅替换第一个且要求唯一）

        Returns:
            ToolResult，成功时返回替换数量信息，失败时返回错误描述

        Example:
            >>> result = tool.execute("/tmp/test.txt", "hello", "world")
            >>> result.content
            'Successfully replaced 1 occurrence(s) in /tmp/test.txt'
        """
        path = Path(file_path)
        if not path.exists():
            return ToolResult(content=f"Error: File not found: {file_path}", is_error=True)
        try:
            content = path.read_text(encoding="utf-8")
        except OSError as e:
            return ToolResult(content=f"Error reading file: {e}", is_error=True)

        # 统计 old_string 在文件中出现的次数
        count = content.count(old_string)
        if count == 0:
            return ToolResult(content=f"Error: old_string not found in {file_path}", is_error=True)
        # 多次匹配但未启用 replace_all 时报错，避免意外修改
        if count > 1 and not replace_all:
            return ToolResult(
                content=f"Error: old_string found {count} times. Use replace_all=true or add more context.",
                is_error=True,
            )

        # 执行替换：replace_all 时替换全部，否则仅替换第一个
        new_content = content.replace(old_string, new_string) if replace_all else content.replace(old_string, new_string, 1)
        try:
            path.write_text(new_content, encoding="utf-8")
        except OSError as e:
            return ToolResult(content=f"Error writing file: {e}", is_error=True)

        replaced = count if replace_all else 1
        return ToolResult(content=f"Successfully replaced {replaced} occurrence(s) in {file_path}")
