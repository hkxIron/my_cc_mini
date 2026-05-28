"""技能系统 — 加载、注册和执行基于(非内置技能) SKILL.md 的技能。

本模块实现了可复用的提示词技能（Skill）系统，每个技能是一个带 YAML
frontmatter 的 Markdown 文件，定义了可复用的提示词模板。

技能来源：
  1. **内置（Bundled）** — 通过代码中 ``register_skill()`` 注册
  2. **项目级（Project）** — 从 ``.cc-mini/skills/<name>/SKILL.md`` 发现
  3. **用户级（User）** — 从 ``~/.cc-mini/skills/<name>/SKILL.md`` 发现

执行模式：
  - **inline**（默认）：提示词注入当前对话
  - **fork**：提示词在隔离的上下文中运行（消息保存/恢复）

Modelled after claude-code's ``src/skills/loadSkillsDir.ts`` and
``src/tools/SkillTool/SkillTool.ts``.

Skills are Markdown files with YAML frontmatter that define reusable prompts.
They can be:
  1. **Bundled** — registered in code via ``register_skill()``
  2. **Project** — discovered from ``.cc-mini/skills/<name>/SKILL.md``
  3. **User** — discovered from ``~/.cc-mini/skills/<name>/SKILL.md``

Execution modes:
  - **inline** (default): prompt injected into current conversation
  - **fork**: prompt runs in an isolated turn (messages saved/restored)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


# ---------------------------------------------------------------------------
# Skill definition
# ---------------------------------------------------------------------------

@dataclass
class Skill:
    """单个技能定义。

    封装技能的元信息和提示词内容，支持静态模板和动态生成两种方式。

    Args:
        name: 技能名称（用作 /command 调用）
        description: 技能描述
        when_to_use: 何时使用该技能的说明
        user_invocable: 是否允许用户直接调用
        disable_model_invocation: 是否禁止模型自动调用
        allowed_tools: 技能执行时允许使用的工具列表
        model: 指定使用的模型（None 使用默认）
        context: 执行模式 "inline" 或 "fork"
        argument_hint: 参数提示文本
        paths: gitignore 风格的路径匹配模式
        source: 技能来源 "bundled"/"project"/"user"
        skill_root: 技能根目录（用于 $SKILL_DIR 变量替换）
        _prompt_text: 静态提示词文本（SKILL.md body）
        _prompt_fn: 动态提示词生成函数（用于内置技能）

    Example:
        >>> skill = Skill(name="review", description="代码审查")
        >>> skill.get_prompt("focus on security")
    """
    name: str
    description: str = ""
    when_to_use: str = ""
    user_invocable: bool = True
    disable_model_invocation: bool = False
    allowed_tools: list[str] = field(default_factory=list)
    model: str | None = None
    context: str = "inline"          # "inline" or "fork"
    argument_hint: str = ""
    paths: list[str] = field(default_factory=list)  # gitignore-style patterns
    source: str = "project"          # "bundled", "project", "user"
    skill_root: str | None = None    # base dir for $SKILL_DIR substitution

    # The prompt content (body of SKILL.md, after frontmatter)
    _prompt_text: str = ""
    # Or a dynamic prompt generator (for bundled skills)
    _prompt_fn: Callable[[str], str] | None = None

    def get_prompt(self, args: str = "") -> str:
        """获取最终的提示词文本，执行变量替换。

        支持以下变量替换：
        - $ARGUMENTS → 用户传入的参数
        - ${CLAUDE_SKILL_DIR} → 技能根目录
        - ${argument_hint} → 用户参数（按参数提示名替换）

        Args:
            args: 用户传入的参数字符串

        Returns:
            完成变量替换后的提示词文本

        Example:
            >>> skill = Skill(name="test", _prompt_text="Run $ARGUMENTS")
            >>> skill.get_prompt("pytest -v")
            "Run pytest -v"
        """
        if self._prompt_fn is not None:
            return self._prompt_fn(args)
        text = self._prompt_text
        # Variable substitution (matches claude-code's processPromptSlashCommand)
        text = text.replace("$ARGUMENTS", args)
        if self.skill_root:
            text = text.replace("${CLAUDE_SKILL_DIR}", self.skill_root)
        if args and self.argument_hint:
            text = text.replace(f"${{{self.argument_hint}}}", args) # 在 Python f-string 中，{{ 和 }} 被用来输出字面花括号 { 和 }。
        return text


# ---------------------------------------------------------------------------
# YAML frontmatter parser (minimal, no PyYAML dependency)
# ---------------------------------------------------------------------------

# 匹配 YAML frontmatter 块的正则表达式（--- 包裹的内容）
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.DOTALL) # ?为非贪婪匹配，最小匹配第一个 --- 包裹的内容


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """将文本拆分为 (frontmatter 字典, body 正文)。

    使用最小化的 key: value 解析器 — 支持字符串、布尔值和
    逗号分隔列表。不处理嵌套 YAML 结构。

    Args:
        text: 包含 YAML frontmatter 的完整文本

    Returns:
        (frontmatter 字典, body 正文) 的元组

    Example:
        >>> _parse_frontmatter("---\\nname: test\\n---\\nbody here")
        ({"name": "test"}, "body here")
    """
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {}, text

    raw = m.group(1) # yaml头
    body = text[m.end():]
    meta: dict[str, Any] = {}

    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" not in line:
            continue
        key, _, val = line.partition(":")
        key = key.strip().lower().replace("-", "_")  # 统一键名格式
        val = val.strip()
        # 布尔值解析
        if val.lower() in ("true", "yes"):
            meta[key] = True
        elif val.lower() in ("false", "no"):
            meta[key] = False
        # 列表解析（逗号分隔）
        elif "," in val:
            meta[key] = [v.strip() for v in val.split(",") if v.strip()]
        # 引号字符串解析
        elif (val.startswith('"') and val.endswith('"')) or \
             (val.startswith("'") and val.endswith("'")):
            meta[key] = val[1:-1]
        else:
            meta[key] = val

    return meta, body


def _skill_from_frontmatter(meta: dict[str, Any], body: str,
                             name: str, source: str,
                             skill_root: str | None = None) -> Skill:
    """从解析后的 frontmatter 和正文构建 Skill 对象。

    Args:
        meta: frontmatter 解析后的字典
        body: SKILL.md 正文内容
        name: 技能名称
        source: 技能来源标识
        skill_root: 技能根目录路径

    Returns:
        构建好的 Skill 实例

    Example:
        >>> skill = _skill_from_frontmatter({"description": "test"}, "body", "test", "project")
    """
    # 处理 allowed_tools 字段，可能是字符串或列表
    allowed = meta.get("allowed_tools", [])
    if isinstance(allowed, str):
        allowed = [t.strip() for t in allowed.split(",") if t.strip()]

    # 处理 paths 字段
    paths = meta.get("paths", [])
    if isinstance(paths, str):
        paths = [p.strip() for p in paths.split(",") if p.strip()]

    return Skill(
        name=meta.get("name", name),
        description=meta.get("description", ""),
        when_to_use=meta.get("when_to_use", ""),
        user_invocable=meta.get("user_invocable", True),
        disable_model_invocation=meta.get("disable_model_invocation", False),
        allowed_tools=allowed,
        model=meta.get("model"),
        context=meta.get("context", "inline"),
        argument_hint=meta.get("arguments", ""),
        paths=paths,
        source=source,
        skill_root=skill_root,
        _prompt_text=body.strip(),
    )


# ---------------------------------------------------------------------------
# Skill registry
# ---------------------------------------------------------------------------

# 全局技能注册表
_REGISTRY: dict[str, Skill] = {}


def register_skill(skill: Skill) -> None:
    """将技能添加到全局注册表。

    Args:
        skill: 要注册的技能实例

    Returns:
        None

    Example:
        >>> register_skill(Skill(name="test", description="test skill"))
    """
    _REGISTRY[skill.name] = skill


def get_skill(name: str) -> Skill | None:
    """按名称查找已注册的技能。

    Args:
        name: 技能名称

    Returns:
        匹配的 Skill 实例，未找到返回 None

    Example:
        >>> skill = get_skill("review")
    """
    return _REGISTRY.get(name)


def list_skills(user_invocable_only: bool = True) -> list[Skill]:
    """列出所有已注册技能，可选过滤仅用户可调用的。

    返回结果按来源和名称排序（内置技能优先）。

    Args:
        user_invocable_only: 是否只返回用户可调用的技能

    Returns:
        排序后的 Skill 列表

    Example:
        >>> skills = list_skills(user_invocable_only=True)
    """
    skills = list(_REGISTRY.values())
    if user_invocable_only:
        skills = [s for s in skills if s.user_invocable]
    # 内置技能bundled排在前面，同来源按名称排序
    return sorted(skills, key=lambda s: (s.source != "bundled", s.name))


def clear_skills(source: str | None = None) -> None:
    """从注册表中移除技能。如果指定来源则只移除该来源的技能。

    Args:
        source: 要清除的来源（None 则清除全部）

    Returns:
        None

    Example:
        >>> clear_skills("project")  # 只清除项目级技能
        >>> clear_skills()           # 清除所有技能
    """
    if source is None:
        _REGISTRY.clear()
    else:
        to_remove = [k for k, v in _REGISTRY.items() if v.source == source]
        for k in to_remove:
            del _REGISTRY[k]


# ---------------------------------------------------------------------------
# Skill discovery from disk
# ---------------------------------------------------------------------------

def load_skills_from_dir(skills_dir: Path, source: str = "project") -> list[Skill]:
    """扫描技能目录，加载并注册发现的技能。

    支持两种目录格式：
    1. 目录格式：``<name>/SKILL.md``（标准格式）
    2. 单文件格式：``<name>.md``（兼容旧版 /commands/ 格式）

    对应 claude-code 的 ``loadSkillsDir.ts`` 目录格式加载逻辑。

    Args:
        skills_dir: 技能目录路径
        source: 技能来源标识（"project" 或 "user"）

    Returns:
        成功加载的 Skill 列表

    Example:
        >>> skills = load_skills_from_dir(Path(".cc-mini/skills"), source="project")
    """
    loaded_skills: list[Skill] = []
    if not skills_dir.is_dir():
        return loaded_skills

    for entry in sorted(skills_dir.iterdir()):
        skill = None
        if entry.is_dir():
            # 标准目录格式：查找 SKILL.md
            skill_md = entry / "SKILL.md"
            if not skill_md.exists():
                # 后备方案：查找目录中的任意 .md 文件
                md_files = list(entry.glob("*.md"))
                if md_files:
                    skill_md = md_files[0]
                else:
                    continue
            try:
                text = skill_md.read_text(encoding="utf-8")
            except Exception:
                continue
            meta, body = _parse_frontmatter(text)
            skill = _skill_from_frontmatter(
                meta, body,
                name=entry.name,
                source=source,
                skill_root=str(entry),
            )
        elif entry.suffix == ".md" and entry.is_file():
            # 兼容旧版单文件格式
            try:
                text = entry.read_text(encoding="utf-8")
            except Exception:
                continue
            meta, body = _parse_frontmatter(text)
            skill = _skill_from_frontmatter(
                meta, body,
                name=entry.stem,
                source=source,
                skill_root=str(entry.parent),
            )

        # 只注册有提示词内容的技能
        if skill and skill._prompt_text:
            register_skill(skill)
            loaded_skills.append(skill)

    return loaded_skills


def discover_skills(cwd: str | None = None) -> list[Skill]:
    """从标准位置发现并注册技能。

    搜索顺序（对应 claude-code 的四层层级结构）：
      1. 内置技能（已通过 ``register_bundled_skills()`` 注册）
      2. 用户级技能：``~/.cc-mini/skills/``
      3. 项目级技能：``{cwd}/.cc-mini/skills/``

    Args:
        cwd: 当前工作目录（None 则不扫描项目级技能）

    Returns:
        新加载的技能列表（不包含已注册的内置技能）

    Example:
        >>> new_skills = discover_skills("/home/user/my-project")
    """
    loaded: list[Skill] = []

    # 用户级技能
    user_dir = Path.home() / ".cc-mini" / "skills"
    loaded.extend(load_skills_from_dir(user_dir, source="user"))

    # 项目级技能
    if cwd:
        project_dir = Path(cwd) / ".cc-mini" / "skills"
        loaded.extend(load_skills_from_dir(project_dir, source="project"))

    return loaded


# ---------------------------------------------------------------------------
# System prompt section
# ---------------------------------------------------------------------------

def build_skills_prompt_section() -> str:
    """构建系统提示词中的技能列表部分。

    对应 claude-code 的 ``SkillTool/prompt.ts`` — 列出可用技能，
    让模型知道可以通过 /skill-name 调用哪些技能。

    Returns:
        技能列表的 Markdown 格式字符串，无技能时返回空字符串

    Example:
        >>> section = build_skills_prompt_section()
        >>> "Available Skills" in section
        - kibana: Search and visualize data in Kibana
        - kubectl: Run kubectl commands
        - git: Run git commands
        - docker: Run docker commands
    """
    skills: list[Skill] = list_skills(user_invocable_only=False)
    if not skills:
        return ""

    lines = ["# Available Skills", ""]
    for s in skills:
        desc = s.description or "(no description)"
        line = f"- /{s.name}: {desc}"
        if s.when_to_use:
            line += f" — {s.when_to_use}"
        lines.append(line)

    return "\n".join(lines)
