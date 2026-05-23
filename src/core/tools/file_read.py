"""
文件读取工具模块。

提供 FileReadTool 类，用于读取本地文件系统中的文件内容。
支持分页读取大文件，返回带行号的文件内容。
"""

from pathlib import Path
from .base import Tool, ToolResult


class FileReadTool(Tool):
    """
    文件读取工具。

    读取指定文件的内容并附加行号（1-indexed）返回。
    支持通过 offset 和 limit 参数实现大文件的分块读取。

    Example:
        >>> tool = FileReadTool()
        >>> result = tool.execute(file_path="/path/to/file.py")
        >>> print(result.content)
        '1\\tdef hello():\\n2\\t    pass\\n'
    """

    name = "Read" # Tool抽象类的属性
    description = (
        "Reads a file from the local filesystem. "
        "Returns content with line numbers (1-indexed). "
        "Use offset and limit to read large files in chunks."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "file_path": {"type": "string", "description": "Absolute path to the file"},
            "offset": {"type": "integer", "description": "Line to start from (0-indexed)", "default": 0},
            "limit": {"type": "integer", "description": "Max lines to return", "default": 2000},
        },
        "required": ["file_path"],
    }

    def is_read_only(self) -> bool:
        """此工具为只读，不会修改文件系统"""
        return True

    def execute(self, file_path: str, offset: int = 0, limit: int = 2000) -> ToolResult:
        """
        读取指定文件并返回带行号的内容。

        Args:
            file_path: 文件的绝对路径
            offset: 起始行偏移量（0-indexed），默认从第一行开始
            limit: 最大返回行数，默认 2000 行

        Returns:
            ToolResult，content 为带行号的文件内容，格式为 "行号\\t内容"

        Example:
            >>> result = tool.execute("/tmp/test.txt", offset=0, limit=10)
            >>> print(result.content)
            '1\\tline one\\n2\\tline two\\n'
        """
        path = Path(file_path)
        if not path.exists():
            return ToolResult(content=f"Error: File not found: {file_path}", is_error=True)
        if not path.is_file():
            return ToolResult(content=f"Error: Not a file: {file_path}", is_error=True)
        try:
            # errors="replace" 避免因编码问题导致读取失败
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            return ToolResult(content=f"Error reading file: {e}", is_error=True)

        # 按行切分并截取指定范围
        lines = content.splitlines(keepends=True)
        sliced = lines[offset: offset + limit]
        # 为每行添加行号前缀（1-indexed）
        numbered = "".join(f"{offset + i + 1}\t{line}" for i, line in enumerate(sliced))

        # 如果文件还有未显示的行，附加提示信息
        if len(lines) > offset + limit:
            numbered += f"\n... ({len(lines) - offset - limit} more lines)"

        return ToolResult(content=numbered)
