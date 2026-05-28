"""
文件 Glob 匹配工具模块。

提供 GlobTool 类，用于根据 glob 模式匹配查找文件。
返回按修改时间倒序排列的匹配文件路径列表。
"""

import glob as glob_module
from pathlib import Path
from .base import Tool, ToolResult


class GlobTool(Tool):
    """
    文件 Glob 模式匹配工具。

    使用 glob 模式（支持 ** 递归匹配）在指定目录下查找文件，
    结果按文件修改时间从新到旧排序返回。

    Example:
        >>> tool = GlobTool()
        >>> result = tool.execute(pattern="**/*.py", path="/home/user/project")
        >>> print(result.content)
        'src/main.py\\nsrc/utils.py\\n...'
    """

    name = "Glob"
    description = "Find files matching a glob pattern. Returns paths sorted by modification time."
    input_schema = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Glob pattern e.g. '**/*.py'"},
            "path": {"type": "string", "description": "Base directory to search (default: cwd)"},
        },
        "required": ["pattern"],
    }

    def is_read_only(self) -> bool:
        """此工具为只读，不会修改文件系统"""
        return True

    def execute(self, pattern: str, path: str = ".") -> ToolResult:
        """
        根据 glob 模式查找文件。

        Args:
            pattern: glob 匹配模式，如 "**/*.py" 匹配所有 Python 文件
            path: 搜索的基准目录路径，默认为当前工作目录

        Returns:
            ToolResult，content 为换行分隔的匹配文件路径列表（按修改时间倒序）

        Example:
            >>> result = tool.execute("*.txt", "/tmp")
            >>> result.content
            'notes.txt\\nreadme.txt'
        """
        base = Path(path).resolve()
        if not base.exists():
            return ToolResult(content=f"Error: Directory not found: {path}", is_error=True)

        # 执行 glob 匹配，recursive=True 支持 ** 递归
        matches = glob_module.glob(pattern, root_dir=str(base), recursive=True)
        # 按文件修改时间倒序排列（最新修改的排在前面）
        matches = sorted(matches, key=lambda p: (base / p).stat().st_mtime, reverse=True)

        if not matches:
            return ToolResult(content="No files found matching the pattern.")
        return ToolResult(content="\n".join(matches)) # 注意：这里为了简化，用换行符分隔路径列表，openclaw里一般用\0分隔以支持路径中包含换行符的情况，但这里为了可读性用\n分隔了。
