"""
文件写入工具模块。

提供 FileWriteTool 类，用于创建新文件或完全覆盖已有文件。
自动创建不存在的父目录。如果只需修改文件的部分内容，应使用 FileEditTool。
"""

from pathlib import Path
from .base import Tool, ToolResult


class FileWriteTool(Tool):
    """
    文件写入工具。

    创建新文件或完全覆盖已有文件的全部内容。
    如果目标路径的父目录不存在，会自动递归创建。

    Example:
        >>> tool = FileWriteTool()
        >>> result = tool.execute(file_path="/tmp/new_file.txt", content="Hello World\\n")
        >>> result.content
        'Successfully wrote 1 lines to /tmp/new_file.txt'
    """

    name = "Write"
    description = (
        "Creates a new file or completely overwrites an existing file. "
        "Parent directories are created automatically if they don't exist. "
        "Use the Edit tool instead if you only need to change part of a file."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "file_path": {"type": "string", "description": "Absolute path to the file to write"},
            "content": {"type": "string", "description": "The full content to write to the file"},
        },
        "required": ["file_path", "content"],
    }

    def execute(self, file_path: str, content: str) -> ToolResult:
        """
        将内容写入指定文件。

        如果文件已存在则完全覆盖，如果文件不存在则创建（包括必要的父目录）。

        Args:
            file_path: 文件的绝对路径
            content: 要写入文件的完整内容

        Returns:
            ToolResult，成功时返回写入的行数信息，失败时返回错误描述

        Example:
            >>> result = tool.execute("/tmp/hello.py", "print('hello')\\n")
            >>> result.content
            "Successfully wrote 1 lines to /tmp/hello.py"
        """
        path = Path(file_path)
        try:
            # 递归创建父目录，exist_ok=True 避免目录已存在时报错
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        except OSError as e:
            return ToolResult(content=f"Error writing file: {e}", is_error=True)

        # 计算写入的行数：换行符数量 + 最后一行是否无换行结尾
        lines = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
        return ToolResult(content=f"Successfully wrote {lines} lines to {file_path}")
