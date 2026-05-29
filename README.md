<div align="center">

# cc-mini

**Ultra-light Harness scaffolding for AI agents**

Claude Code is a powerful AI agent that can write code, research, and implement tasks. cc-mini is a lightweight harness for Claude Code that adds features like interactive REPL, session persistence, and permission system.
注意：仅作为代码助手

**Agentic** &nbsp;·&nbsp; **Built to Extend** &nbsp;·&nbsp; **From Claude Code**
<br>

The entire core is `~1000 lines of Python`

</div>

---

### **NEW: Buddy — AI Companion with Custom Sprites**

> Your coding companion lives in the terminal. Type `/buddy` to hatch it. Supports custom ASCII species — bring your own Pikachu!

![Custom Pikachu buddy companion](assets/buddy-pikachu.jpg)

[Full Buddy docs &rarr;](docs/buddy.md)

---

## Features

### Core

- **Interactive REPL** with streaming output, command history, slash command autocomplete
- **Agentic tool loop** — Claude calls tools autonomously until the task is complete
- **6 built-in tools**: `Read`, `Edit`, `Write`, `Glob`, `Grep`, `Bash`
- **Permission system** — reads auto-approved, writes/bash ask for confirmation
- **Session persistence** — auto-save conversations, `/resume` to continue later
- **Context compression** — auto-compact when approaching token limits
- **Anthropic + OpenAI compatible** — works with any compatible API endpoint

### Advanced (from unreleased Claude Code features)

| Feature | Description | Docs |
|---------|-------------|------|
| **Coordinator Mode** | Background workers for parallel research and implementation | [docs &rarr;](docs/coordinator.md) |
| **Buddy** | Tamagotchi AI pet with personality, stats, and speech bubbles | [docs &rarr;](docs/buddy.md) |
| **KAIROS Memory** | Cross-session memory with auto-consolidation | [docs &rarr;](docs/memory.md) |
| **Skills** | One-command workflows: `/review`, `/commit`, `/test`, `/simplify` | [docs &rarr;](docs/skills.md) |
| **Sandbox** | Bubblewrap isolation for bash commands | [docs &rarr;](docs/sandbox.md) |

---

## Quick Start

### Requirements

- Python 3.10+ (3.11+ recommended)
- An API key for [Anthropic](https://console.anthropic.com/) or any OpenAI-compatible provider

### Install

```bash
# One-line install (recommended)
curl -fsSL https://raw.githubusercontent.com/e10nMa2k/cc-mini/main/install.sh | bash

# Or manual
git clone https://github.com/e10nMa2k/cc-mini.git
cd cc-mini
pip install -e ".[dev]"
```



pip install -e 就是 editable（可编辑）模式，安装时创建的是指向源码目录的符号链接，不是拷贝。改了代码立即生效，无需重新安装。
只有以下情况需要重新 pip install -e .：

修改了 pyproject.toml 中的依赖项（新增/删除第三方包）
修改了入口点（[project.scripts]）配置


pip install -e ".[dev]" 拆开理解：

部分	含义
pip install	安装 Python 包
-e	editable 模式，不复制代码，创建链接指向源码目录，改代码即时生效
.	当前目录的项目（读取 pyproject.toml）
[dev]	额外安装 optional-dependencies 中的 dev 组（pytest 等）
具体做了这几件事：

注册包到 sys.path — Python 能 import core 找到 src/core/
安装主依赖 — pyproject.toml 中 dependencies 列的包（anthropic、openai、httpx 等）
安装 dev 依赖 — pytest、pytest-asyncio
创建 CLI 入口点 — 在系统 PATH 中生成 cc-mini 可执行脚本，指向 core.main:main
如果不加 [dev]，就只装主依赖，不装 pytest。

生成的 shell 脚本内容：
cat /home/hkx/miniforge3/envs/py311/bin/cc-mini

```bash
#!/home/hkx/miniforge3/envs/py311/bin/python3.11
import sys 
from core.main import main                                                                                                                                                                                                                    
if __name__ == '__main__':
    if sys.argv[0].endswith('.exe'):
        sys.argv[0] = sys.argv[0][:-4]
    sys.exit(main())

```

这是 pip install -e . 自动生成的入口点脚本——一个极简的 Python 文件：

用 shebang 指定解释器（#!/home/hkx/miniforge3/envs/py311/bin/python3.11）
from core.main import main — 导入你项目的 main() 函数
sys.exit(main()) — 执行它
所以终端输入 cc-mini 时，实际就是运行这个脚本，最终调用 src/core/main.py 中的 main() 函数。它只是一个"跳板"，真正的代码还在你的源码目录里。

为何用module的方式就能正确运行，而之前的program方式就不行？
核心区别在于 Python 是否知道文件属于哪个包：

"program": "src/core/main.py" — 等价于 python src/core/main.py

Python 把 main.py 当作一个独立脚本，__name__ 是 "__main__"，__package__ 是 None。它不知道 main.py 属于 core 包，所以 from .config import ... 中的 . 无法解析。

"module": "core.main" — 等价于 python -m core.main

Python 先在 sys.path 中找到 core 包（因为 pip install -e . 注册过），然后加载 core.main 模块。此时 __package__ 是 "core"，Python 知道 .config 就是 core.config，相对导入正常工作。

简单类比：

program 模式：你直接翻开书的第 50 页来读，不知道这本书叫什么
module 模式：你从书的目录出发，找到第 3 章第 2 节来读，知道整本书的结构

### Set API Key

```bash
# Anthropic
export ANTHROPIC_API_KEY=sk-ant-...

# Or OpenAI-compatible
export CC_MINI_PROVIDER=openai
export OPENAI_API_KEY=sk-...
export OPENAI_BASE_URL=https://your-gateway.example.com/v1
```

### Run

```bash
cc-mini                              # Interactive REPL
cc-mini "what tests exist?"          # One-shot prompt
cc-mini -p "summarize this codebase" # Print and exit
cc-mini --auto-approve               # Skip permission prompts
cc-mini --resume 1                   # Resume previous session
cc-mini --coordinator                # Coordinator mode
```

### First Session Demo

```
cc-mini

> list all python files in this project
↳ Glob(**/*.py) ✓
Found 12 Python files...

> read engine.py and explain the tool loop
↳ Read(src/core/engine.py) ✓
The submit() method implements an agentic loop...

> /buddy
Hatching your companion...
✨ SHINY LEGENDARY DUCK
Glitch Quack hatched! ★★★★★

> /review
Running skill: /review…
↳ Bash(git diff) … ✓ done
## Code Review: no issues found ✓
```

[Full configuration docs &rarr;](docs/configuration.md)

---

## Tools

| Tool | Description | Permission |
|------|-------------|------------|
| `Read` | Read file contents | auto-approved |
| `Glob` | Find files by pattern | auto-approved |
| `Grep` | Search file contents | auto-approved |
| `Edit` | Edit file (string replacement) | requires confirmation |
| `Write` | Write/create file | requires confirmation |
| `Bash` | Run shell command | requires confirmation |

Coordinator mode adds: `Agent` (spawn worker), `SendMessage` (continue worker), `TaskStop` (stop worker). See [coordinator docs](docs/coordinator.md).

---

## Slash Commands

| Command | Description |
|---------|-------------|
| `/help` | Show all available commands |
| `/compact` | Compress conversation context |
| `/resume` | Resume a past session |
| `/history` | List saved sessions |
| `/clear` | Clear conversation, start new session |
| `/skills` | List all available skills |
| `/buddy` | Companion pet — hatch, pet, stats |
| `/review` | Code review (skill) |
| `/commit` | Git commit (skill) |
| `/test` | Run tests (skill) |
| `/simplify` | Review and fix code (skill) |

Type `/` to see autocomplete suggestions.

---

## Project Structure

```
src/core/
├── main.py           # CLI entry point + REPL
├── engine.py         # Streaming API loop + tool execution
├── llm.py            # LLM client (Anthropic + OpenAI)
├── config.py         # Configuration (CLI, env, TOML)
├── context.py        # System prompt builder
├── commands.py       # Slash command system
├── session.py        # Session persistence
├── compact.py        # Context compression
├── coordinator.py    # Coordinator mode
├── worker_manager.py # Background worker lifecycle
├── skills.py         # Skill loader and registry
├── skills_bundled.py # Built-in skills (simplify, review, commit, test)
├── memory.py         # KAIROS memory system
├── permissions.py    # Permission checker
├── cost_tracker.py   # Token usage tracking
├── _keylistener.py   # Esc/Ctrl+C detection
├── sandbox/          # Bubblewrap sandbox subsystem
├── tools/            # Tool implementations
└── buddy/            # AI companion pet system
```

## Running Tests

```bash
pytest tests/ -v
pytest tests/ -v -k "not integration"  # skip bwrap tests
pytest tests/test_tools.py # 执行某个单测
```

---

## Documentation

| Topic | Link |
|-------|------|
| Configuration (API keys, TOML, CLI flags) | [docs/configuration.md](docs/configuration.md) |
| Buddy (AI companion pet) | [docs/buddy.md](docs/buddy.md) |
| Coordinator Mode (background workers) | [docs/coordinator.md](docs/coordinator.md) |
| KAIROS Memory System | [docs/memory.md](docs/memory.md) |
| Skills (custom workflows) | [docs/skills.md](docs/skills.md) |
| Sandbox (bash isolation) | [docs/sandbox.md](docs/sandbox.md) |



原项目地址：
https://github.com/e10nMa2k/cc-mini


它不是真正的二进制文件，而是一个由 pip 自动生成的 Python 脚本包装器（shim）。

原因在 pyproject.toml 中的这段配置：


[project.scripts]
cc-mini = "core.main:main"
pip install -e . 时，pip 看到 [project.scripts] 就会在环境的 bin/ 目录下生成一个可执行脚本。它的内容就是你看到的：

二进制"~/miniforge3/envs/py311/bin/cc-mini"的内容如下,是一个shebang行和一个 Python 脚本，用于启动项目。

#!$HOME/miniforge3/envs/py311/bin/python3.11
from core.main import main
sys.exit(main())

本质上只是一个带 shebang 的 Python 启动脚本，让你可以直接在终端输入 cc-mini 来运行项目，而不用每次都写 python -m core.main。

因为是 -e（editable）安装，实际代码仍然指向你的源码目录 {project_dir}/src/core/，修改源码后无需重新安装即可生效。


整个链路是这样的：

pyproject.toml 中配置了：

[tool.hatch.build.targets.wheel]
packages = ["src/core"]
这告诉构建工具：包的源码在 src/core 目录下，包名为 core。

pip install -e . 时，hatch 在 site-packages 中生成了一个 .pth 文件：

$HOME/miniforge3/envs/py311/lib/python3.11/site-packages/_editable_impl_cc_mini.pth
内容是：

$HOME/data/work/open/cc-mini/src
Python 启动时会自动读取 site-packages 中所有 .pth 文件，把里面的路径加入 sys.path。

所以当执行 from core.main import main 时，Python 在 sys.path 中找到 $HOME/data/work/open/cc-mini/src，然后定位到 $HOME/data/work/open/cc-mini/src/core/main.py。

简而言之：.pth 文件把你的 src/ 目录注册到了 Python 的搜索路径中，所以 core 包可以被直接 import。