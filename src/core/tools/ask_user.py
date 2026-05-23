"""AskUserQuestion tool — lets the model ask the user multiple-choice questions.

Ported from claude-code-main's ``AskUserQuestionTool.tsx`` +
``QuestionView.tsx`` + ``use-select-input.ts``.

Uses prompt_toolkit for proper terminal handling (avoids EscListener cbreak
conflicts) and provides an arrow-key navigable menu with inline text input
for the "Other" option — matching the official behavior:

- Other is an inline text input, not a separate prompt
- Arrow up/down navigate even while in Other's text input
- Regular characters type into the Other buffer when focused
- Number keys: on regular options → quick-select; on Other → type into buffer
- Enter on regular option → immediate select; on Other → submit typed text
- Esc on Other with text → clear text, move up; without text → cancel

本模块实现了交互式问答工具，允许模型向用户提出单选/多选问题，
并通过终端 UI 收集用户的选择结果。
"""

from __future__ import annotations

from .base import Tool, ToolResult

# Internal sentinel — never surfaced to the model.
# 内部哨兵值，用于标识 "Other" 选项未输入内容的情况，不会暴露给模型
_OTHER = "__other__"


# ---------------------------------------------------------------------------
# Interactive selector built on prompt_toolkit
# ---------------------------------------------------------------------------

def _select_one(question: str, labels: list[str], descriptions: list[str]) -> str | None:
    """Arrow-key navigable single-select menu matching official Claude Code.

    The last option is always "Other" which shows an inline text input when
    focused.  Returns the selected label, the typed text (for Other), or
    ``None`` on cancellation.

    基于 prompt_toolkit 实现的单选交互菜单。支持方向键导航、数字快捷键选择，
    以及 "Other" 选项的内联文本输入。

    Args:
        question: 要向用户展示的问题文本
        labels: 选项标签列表（最后一个应为 "Other"）
        descriptions: 各选项的描述文本列表

    Returns:
        用户选择的标签字符串，或 Other 输入的文本，取消时返回 None

    Example:
        >>> result = _select_one("选择语言", ["Python", "Java", "Other"], ["", "", ""])
        >>> # 用户选择后返回 "Python" 或自定义输入的文本
    """
    from prompt_toolkit import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import Layout
    from prompt_toolkit.layout.containers import Window
    from prompt_toolkit.layout.controls import FormattedTextControl

    other_idx = len(labels) - 1  # 最后一项始终为 Other 选项
    cursor = [0]  # 当前光标位置（用列表以便在闭包中修改）
    text_buf: list[str] = [""]   # Other 选项的可变文本缓冲区
    result: list[str] = []  # 存储最终选择结果

    kb = KeyBindings()

    def _on_other() -> bool:
        """判断当前光标是否在 Other 选项上"""
        return cursor[0] == other_idx

    # --- Arrow navigation (always works, even in Other input) ---------------

    @kb.add("up")
    def _up(event):
        cursor[0] = (cursor[0] - 1) % len(labels)

    @kb.add("down")
    def _down(event):
        cursor[0] = (cursor[0] + 1) % len(labels)

    # --- Enter: select regular option or submit Other text ------------------

    @kb.add("enter")
    def _enter(event):
        if _on_other():
            if text_buf[0]:
                result.append(text_buf[0])
            else:
                result.append(_OTHER)  # Other 为空时视为取消
        else:
            result.append(labels[cursor[0]])
        event.app.exit()

    # --- Esc / Ctrl-C -------------------------------------------------------

    @kb.add("c-c")
    def _cancel(event):
        event.app.exit()

    @kb.add("escape")
    def _esc(event):
        if _on_other() and text_buf[0]:
            # Clear text and move cursor up (matches official: Esc exits input)
            # 清除 Other 输入的文本并将光标移至上方选项
            text_buf[0] = ""
            cursor[0] = max(other_idx - 1, 0)
        else:
            event.app.exit()

    # --- Backspace in Other -------------------------------------------------

    @kb.add("backspace")
    def _bs(event):
        if _on_other():
            text_buf[0] = text_buf[0][:-1]

    # --- Printable characters -----------------------------------------------
    # On regular option: number keys quick-select; other chars jump to Other.
    # On Other: all printable chars type into the buffer.

    @kb.add("<any>")
    def _char(event):
        ch = event.data
        if not ch or not ch.isprintable():
            return

        if _on_other():
            # 在 Other 选项上：字符输入到文本缓冲区
            text_buf[0] += ch
            return

        # Not on Other — check for number quick-select
        # 不在 Other 上时，检查是否为数字快捷键
        if ch.isdigit():
            idx = int(ch) - 1
            if 0 <= idx < len(labels):
                if idx == other_idx:
                    # Number key on Other: just focus it (matches official)
                    # 数字键对应 Other：仅聚焦到 Other 选项
                    cursor[0] = other_idx
                else:
                    # Number key on regular option: immediate select
                    # 数字键对应常规选项：立即选中
                    result.append(labels[idx])
                    event.app.exit()
            return

        # Non-digit char on regular option → jump to Other and start typing
        # 非数字字符在常规选项上 → 跳转到 Other 并开始输入
        cursor[0] = other_idx
        text_buf[0] += ch

    # --- Rendering ----------------------------------------------------------

    def _get_tokens():
        """构建 prompt_toolkit 所需的格式化文本 token 列表"""
        tokens = [("bold", f"? {question}\n")]
        for i, (label, desc) in enumerate(zip(labels, descriptions)):
            is_cur = i == cursor[0]
            prefix = "  ❯ " if is_cur else "    "
            style = "ansibrightcyan" if is_cur else ""

            if i == other_idx:
                # "Other" 行 — 内联文本输入（匹配官方行为）
                if text_buf[0]:
                    tokens.append((style, f"{prefix}{i+1}) "))
                    tokens.append(("ansibrightgreen bold", text_buf[0]))
                    if is_cur:
                        tokens.append(("ansigray", "█"))
                elif is_cur:
                    tokens.append((style, f"{prefix}{i+1}) "))
                    tokens.append(("ansigray", "Type something."))
                else:
                    tokens.append(("ansigray" if not is_cur else style, f"{prefix}{i+1}) {label}"))
            else:
                tokens.append((style, f"{prefix}{i+1}) {label}"))
                if desc:
                    tokens.append(("ansigray", f" — {desc}"))
            tokens.append(("", "\n"))

        # 底部提示栏
        if _on_other() and text_buf[0]:
            tokens.append(("ansigray", "  ↵ submit · esc clear"))
        else:
            tokens.append(("ansigray", "  ↑↓ navigate · ↵ select"))
        return tokens

    control = FormattedTextControl(_get_tokens)
    app: Application = Application(
        layout=Layout(Window(control)),
        key_bindings=kb,
        full_screen=False,
    )

    try:
        app.run()
    except (EOFError, KeyboardInterrupt):
        return None

    if not result:
        return None
    # 如果结果是内部哨兵值 _OTHER 则视为取消
    return result[0] if result[0] != _OTHER else None


def _select_multi(question: str, labels: list[str], descriptions: list[str]) -> list[str] | None:
    """Arrow-key navigable multi-select menu with inline Other text input.

    Space to toggle, Enter to confirm.  Matches official behavior:
    arrow keys always navigate, typing on Other goes into text buffer,
    space toggles checkmark.

    基于 prompt_toolkit 实现的多选交互菜单。支持空格切换选中状态，
    回车确认选择。

    Args:
        question: 要向用户展示的问题文本
        labels: 选项标签列表（最后一个应为 "Other"）
        descriptions: 各选项的描述文本列表

    Returns:
        用户选中的标签列表，取消时返回 None

    Example:
        >>> result = _select_multi("选择框架", ["Flask", "Django", "Other"], ["", "", ""])
        >>> # 用户可多选，返回如 ["Flask", "Django"]
    """
    from prompt_toolkit import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.layout import Layout
    from prompt_toolkit.layout.containers import Window
    from prompt_toolkit.layout.controls import FormattedTextControl

    other_idx = len(labels) - 1  # 最后一项始终为 Other
    cursor = [0]
    checked: set[int] = set()  # 已选中的选项索引集合
    text_buf: list[str] = [""]  # Other 选项的文本缓冲区
    confirmed = [False]  # 标记用户是否确认提交

    kb = KeyBindings()

    def _on_other() -> bool:
        """判断当前光标是否在 Other 选项上"""
        return cursor[0] == other_idx

    @kb.add("up")
    def _up(event):
        cursor[0] = (cursor[0] - 1) % len(labels)

    @kb.add("down")
    def _down(event):
        cursor[0] = (cursor[0] + 1) % len(labels)

    @kb.add("space")
    def _toggle(event):
        if _on_other():
            # 在 Other 选项上按空格 → 将空格字符输入缓冲区
            text_buf[0] += " "
            checked.add(other_idx)
            return
        # 切换常规选项的选中状态
        idx = cursor[0]
        if idx in checked:
            checked.discard(idx)
        else:
            checked.add(idx)

    @kb.add("enter")
    def _confirm(event):
        confirmed[0] = True
        event.app.exit()

    @kb.add("c-c")
    def _cancel_cc(event):
        event.app.exit()

    @kb.add("escape")
    def _esc(event):
        if _on_other() and text_buf[0]:
            # 清除 Other 文本并取消选中
            text_buf[0] = ""
            checked.discard(other_idx)
            cursor[0] = max(other_idx - 1, 0)
        else:
            event.app.exit()

    @kb.add("backspace")
    def _bs(event):
        if _on_other():
            text_buf[0] = text_buf[0][:-1]
            # 文本清空时取消 Other 的选中状态
            if not text_buf[0]:
                checked.discard(other_idx)

    @kb.add("<any>")
    def _char(event):
        ch = event.data
        if not ch or not ch.isprintable():
            return
        if _on_other():
            # 在 Other 上输入字符到缓冲区
            text_buf[0] += ch
            checked.add(other_idx)
            return
        # Non-Other: number key focuses option, other chars jump to Other
        # 非 Other：数字键聚焦选项，其他字符跳转到 Other
        if ch.isdigit():
            idx = int(ch) - 1
            if 0 <= idx < len(labels):
                cursor[0] = idx
            return
        cursor[0] = other_idx
        text_buf[0] += ch
        checked.add(other_idx)

    def _get_tokens():
        """构建多选菜单的格式化文本 token 列表"""
        tokens = [("bold", f"? {question}\n")]
        for i, (label, desc) in enumerate(zip(labels, descriptions)):
            is_cur = i == cursor[0]
            mark = "✓" if i in checked else " "
            prefix = "  ❯ " if is_cur else "    "
            style = "ansibrightcyan" if is_cur else ""

            if i == other_idx:
                if text_buf[0]:
                    tokens.append((style, f"{prefix}[{mark}] {i+1}) "))
                    tokens.append(("ansibrightgreen bold", text_buf[0]))
                    if is_cur:
                        tokens.append(("ansigray", "█"))
                elif is_cur:
                    tokens.append((style, f"{prefix}[{mark}] {i+1}) "))
                    tokens.append(("ansigray", "Type something"))
                else:
                    tokens.append(("ansigray" if not is_cur else style, f"{prefix}[{mark}] {i+1}) {label}"))
            else:
                tokens.append((style, f"{prefix}[{mark}] {i+1}) {label}"))
                if desc:
                    tokens.append(("ansigray", f" — {desc}"))
            tokens.append(("", "\n"))

        tokens.append(("ansigray", "  ↑↓ navigate · space toggle · ↵ submit"))
        return tokens

    control = FormattedTextControl(_get_tokens)
    app: Application = Application(
        layout=Layout(Window(control)),
        key_bindings=kb,
        full_screen=False,
    )

    try:
        app.run()
    except (EOFError, KeyboardInterrupt):
        return None

    # 用户未按 Enter 确认则视为取消
    if not confirmed[0]:
        return None

    # 收集所有选中的结果
    results: list[str] = []
    for i in sorted(checked):
        if i == other_idx:
            # Other 选项只在有文本时才加入结果
            if text_buf[0]:
                results.append(text_buf[0])
        else:
            results.append(labels[i])
    return results


# ---------------------------------------------------------------------------
# Tool class
# ---------------------------------------------------------------------------

class AskUserQuestionTool(Tool):
    """
    向用户提问工具。

    允许模型向用户提出带有预定义选项的问题，支持单选和多选模式。
    每个问题包含 2-4 个预定义选项，外加一个自动附加的 "Other" 自由输入选项。

    Example:
        >>> tool = AskUserQuestionTool()
        >>> result = tool.execute(questions=[{
        ...     "question": "选择部署环境",
        ...     "options": [
        ...         {"label": "生产环境", "description": "正式线上环境"},
        ...         {"label": "测试环境", "description": "QA 测试环境"},
        ...     ]
        ... }])
    """

    @property
    def name(self) -> str:
        return "AskUserQuestion"

    @property
    def description(self) -> str:
        return (
            "Ask the user a question with predefined options. Use this to gather "
            "preferences, clarify ambiguous instructions, or get decisions on "
            "implementation choices. Each question has 2-4 options plus an automatic "
            "'Other' option for free-form input."
        )

    @property
    def input_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "questions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "question": {"type": "string"},
                            "options": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "label": {"type": "string"},
                                        "description": {"type": "string"},
                                    },
                                    "required": ["label", "description"],
                                },
                                "minItems": 2,
                                "maxItems": 4,
                            },
                            "multiSelect": {"type": "boolean", "default": False},
                        },
                        "required": ["question", "options"],
                    },
                    "minItems": 1,
                    "maxItems": 4,
                }
            },
            "required": ["questions"],
        }

    def is_read_only(self) -> bool:
        """此工具为只读，不会修改文件系统"""
        return True

    def execute(self, **kwargs) -> ToolResult:
        """
        执行用户提问交互。

        依次向用户展示每个问题的选项菜单，收集用户的回答。

        Args:
            **kwargs: 包含 questions 列表，每个问题包含 question、options 和可选的 multiSelect

        Returns:
            ToolResult，content 为用户的回答汇总文本

        Example:
            >>> result = tool.execute(questions=[{"question": "Q?", "options": [...]}])
            >>> print(result.content)
            'User answered:\\nQ? => 选项A'
        """
        questions = kwargs.get("questions", [])
        if not questions:
            return ToolResult(content="No questions provided.", is_error=True)

        answers: list[str] = []

        for q in questions:
            question_text = q.get("question", "")
            options = q.get("options", [])
            multi = q.get("multiSelect", False)

            # Build label/description lists — append "Other" (input option, no description)
            # 构建标签/描述列表 — 追加 "Other" 作为自由输入选项
            labels = [o["label"] for o in options] + ["Other"]
            descs = [o.get("description", "") for o in options] + [""]

            if multi:
                selected = _select_multi(question_text, labels, descs)
                if selected is None:
                    return ToolResult(content="User cancelled the question.", is_error=True)
                answer = ", ".join(selected) if selected else "(no selection)"
            else:
                chosen = _select_one(question_text, labels, descs)
                if chosen is None:
                    return ToolResult(content="User cancelled the question.", is_error=True)
                answer = chosen

            answers.append(f"{question_text} => {answer}")

        result_text = "User answered:\n" + "\n".join(answers)
        return ToolResult(content=result_text)
