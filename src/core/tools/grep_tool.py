"""
正则搜索工具模块。

提供 GrepTool 类，用于在文件中搜索正则表达式模式。
优先使用 ripgrep（rg）进行高性能搜索，当 rg 不可用时回退到纯 Python 实现。
支持文件名匹配过滤、大小写忽略、上下文行显示等功能。
"""

import re
import subprocess
from pathlib import Path
import glob as glob_module
from .base import Tool, ToolResult


class GrepTool(Tool):
    """
    正则表达式搜索工具。

    在文件或目录中搜索匹配正则表达式的内容。优先使用 ripgrep 以获得更好的性能，
    当 ripgrep 未安装时自动回退到纯 Python 的 re 模块实现。

    支持两种输出模式：
    - files_with_matches: 仅返回包含匹配的文件路径
    - content: 返回匹配行及行号

    Example:
        >>> tool = GrepTool()
        >>> result = tool.execute(pattern="def\\s+\\w+", path="/home/user/project", glob="*.py")
        >>> print(result.content)
        'src/main.py\\nsrc/utils.py'
    """

    name = "Grep"
    description = (
        "Search for a regex pattern in files. "
        "Uses ripgrep if available, falls back to Python re. "
        "output_mode='files_with_matches' returns paths; 'content' returns matching lines."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Regex pattern"},
            "path": {"type": "string", "description": "Directory or file to search"},
            "glob": {"type": "string", "description": "File glob filter e.g. '*.py'"},
            "output_mode": {
                "type": "string",
                "enum": ["files_with_matches", "content"],
                "default": "files_with_matches",
            },
            "-i": {"type": "boolean", "description": "Case insensitive", "default": False},
            "-C": {"type": "integer", "description": "Context lines around each match", "default": 0},
        },
        "required": ["pattern"],
    }

    def is_read_only(self) -> bool:
        """此工具为只读，不会修改文件系统"""
        return True

    def execute(self, pattern: str, path: str = ".", glob: str | None = None,
                output_mode: str = "files_with_matches", **kwargs) -> ToolResult:
        """
        在文件中搜索正则表达式模式。

        优先使用 ripgrep (rg) 进行搜索，若 rg 不可用则回退到 Python 实现。

        Args:
            pattern: 正则表达式模式字符串
            path: 搜索的目录或文件路径，默认为当前目录
            glob: 文件名 glob 过滤模式，如 "*.py" 仅搜索 Python 文件
            output_mode: 输出模式，"files_with_matches" 返回文件名，"content" 返回匹配行
            **kwargs: 可选参数，包括 "-i"（忽略大小写）和 "-C"（上下文行数）

        Returns:
            ToolResult，content 为匹配结果（文件路径或匹配行内容）

        Example:
            >>> result = tool.execute("TODO", path="./src", glob="*.py")
            >>> result.content
            'src/main.py\\nsrc/utils.py'
        """
        # 构建 ripgrep 命令行参数
        cmd = ["rg", "--no-heading"]
        if kwargs.get("-i"):
            cmd.append("-i")
        context = kwargs.get("-C", 0)
        if context:
            cmd.extend(["-C", str(context)])
        # -l 仅输出文件名，-n 输出行号和内容
        cmd.append("-l" if output_mode == "files_with_matches" else "-n")
        if glob:
            cmd.extend(["-g", glob])
        cmd.extend([pattern, path])

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            output = result.stdout.strip()
            return ToolResult(content=output if output else "No matches found.")
        except FileNotFoundError:
            # ripgrep 未安装，回退到纯 Python 实现
            return self._python_grep(pattern, path, glob, kwargs.get("-i", False), output_mode)
        except subprocess.TimeoutExpired:
            return ToolResult(content="Error: Search timed out.", is_error=True)

    def _python_grep(self, pattern: str, path: str, glob_filter: str | None,
                     case_insensitive: bool, output_mode: str = "files_with_matches") -> ToolResult:
        """
        纯 Python 实现的正则搜索回退方案。

        当 ripgrep 不可用时使用此方法进行搜索。

        Args:
            pattern: 正则表达式模式字符串
            path: 搜索的目录或文件路径
            glob_filter: 文件名 glob 过滤模式
            case_insensitive: 是否忽略大小写
            output_mode: 输出模式

        Returns:
            ToolResult，content 为匹配结果

        Example:
            >>> result = tool._python_grep("TODO", "./src", "*.py", False, "files_with_matches")
            >>> result.content
            'src/main.py'
        """
        base = Path(path)
        # 根据是否忽略大小写设置正则标志位
        flags = re.IGNORECASE if case_insensitive else 0
        regex = re.compile(pattern, flags)

        # 确定要搜索的文件列表
        if base.is_file():
            files = [base]
        else:
            pat = glob_filter or "**/*"
            files = [base / p for p in glob_module.glob(pat, root_dir=str(base), recursive=True)]

        matched = []
        for f in files:
            if not f.is_file():
                continue
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
                if output_mode == "content":
                    # content 模式：逐行匹配并输出行号
                    for lineno, line in enumerate(text.splitlines(), 1):
                        if regex.search(line):
                            matched.append(f"{f}:{lineno}:{line}")
                else:
                    # files_with_matches 模式：只要文件中有匹配即记录文件路径
                    if regex.search(text):
                        matched.append(str(f))
            except OSError:
                # 跳过无法读取的文件（权限问题等）
                pass

        return ToolResult(content="\n".join(matched) if matched else "No matches found.")
