# CLAUDE.md

本文件为 Claude Code (claude.ai/code) 在此仓库中工作时提供指引。

## 项目简介

cc-mini 是一个轻量级 Python CLI 智能体框架——交互式 REPL，连接 Anthropic 或 OpenAI 兼容的 LLM，让模型在 agentic 循环中调用工具（Read、Write、Edit、Glob、Grep、Bash）直到任务完成。包含会话持久化、上下文压缩、权限系统、协调器模式（后台 worker）、Buddy 伴侣系统、KAIROS 记忆、技能系统和可选的 Bubblewrap 沙箱隔离。

## 构建与运行

```bash
# 安装（可编辑模式，含开发依赖）
pip install -e ".[dev]"

# 运行
cc-mini                        # 交互式 REPL
cc-mini "prompt"               # 单次执行
cc-mini --auto-approve         # 跳过权限确认
cc-mini --coordinator          # 协调器模式（后台 worker）

# 环境变量
export ANTHROPIC_API_KEY=sk-ant-...
# 或使用 OpenAI 兼容接口：
export CC_MINI_PROVIDER=openai
export OPENAI_API_KEY=sk-...
export OPENAI_BASE_URL=https://...
```

## 测试

```bash
pytest tests/ -v                         # 全部测试
pytest tests/ -v -k "not integration"    # 跳过 bwrap 集成测试
pytest tests/test_tools.py               # 单个文件
pytest tests/test_tools.py -k "test_read" # 单个用例
```

需要 Python 3.11+。测试配置在 `pyproject.toml` 的 `[tool.pytest.ini_options]` 中，pythonpath 为 `src/`。

## 架构

**入口**: `src/core/main.py` — CLI 参数解析、REPL 循环（prompt_toolkit）、会话管理、斜杠命令。

**智能体循环**: `src/core/engine.py` — 流式调用 LLM，执行响应中的工具调用，将结果回传，循环直到无工具调用（失败最多重试 3 次）。

**LLM 客户端**: `src/core/llm.py` — 对 Anthropic 和 OpenAI SDK 的 provider 无关封装，流式优先。

**配置解析**: `src/core/config.py` — 优先级：CLI 参数 > 环境变量 > `.cc-mini.toml` > 默认值。

**工具** (`src/core/tools/`)：抽象基类 `Tool`，每个工具定义 `name`、`description`、`input_schema`、`execute()`。Read/Glob/Grep 自动批准；Edit/Write/Bash 需要确认（除非 `--auto-approve`）。

**协调器** (`src/core/coordinator.py`、`worker_manager.py`)：生成共享消息总线的后台 worker 进程，增加 Agent/SendMessage/TaskStop 工具。

**上下文压缩**: `src/core/compact.py` — 当 token 数接近上限（~100K）时，由 LLM 对历史消息进行摘要以释放空间。

**会话**: `src/core/session.py` — 追加写入的 JSONL 格式，存储在 `~/.mini-claude/sessions/`。

**技能**: `src/core/skills.py` + `skills_bundled.py` — 可发现的 `SKILL.md` 文件（内置、项目级、用户级），定义一键工作流。

**Buddy 伴侣**: `src/core/buddy/` — 电子宠物风格的伴侣，LLM 生成反应，含 Pokemon 小游戏（`buddy/poke_game/`）。

**沙箱**: `src/core/sandbox/` — 可选的 Bubblewrap (bwrap) bash 命令隔离。

**记忆**: `src/core/memory.py` — KAIROS 跨会话记忆系统，支持自动整合。
