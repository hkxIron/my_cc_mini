#!/usr/bin/env bash
# 使用 env 查找 bash 解释器，增强跨平台兼容性
set -euo pipefail
# -e: 命令失败时立即退出; -u: 使用未定义变量时报错; -o pipefail: 管道中任一命令失败则整体失败

REPO="https://github.com/e10nMa2k/cc-mini.git"
# 安装目录，优先使用环境变量 CC_MINI_INSTALL_DIR，默认为 ~/.cc-mini
INSTALL_DIR="${CC_MINI_INSTALL_DIR:-$HOME/.cc-mini}"
# 安装分支，优先使用环境变量 CC_MINI_BRANCH，默认为 main
BRANCH="${CC_MINI_BRANCH:-main}"

# ── Colors ────────────────────────────────────────────────────────────────────
# 定义终端 ANSI 颜色转义码，用于彩色输出
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'
BOLD='\033[1m'; RESET='\033[0m'
# 四个日志函数：普通信息、成功、警告、致命错误（会 exit 1）
info()    { printf "${CYAN}[cc-mini]${RESET} %s\n" "$*"; }
success() { printf "${GREEN}[cc-mini]${RESET} ${BOLD}%s${RESET}\n" "$*"; }
warn()    { printf "${YELLOW}[cc-mini]${RESET} %s\n" "$*" >&2; }
die()     { printf "${RED}[cc-mini] ERROR:${RESET} %s\n" "$*" >&2; exit 1; }

# ── Detect Python 3.11+ ───────────────────────────────────────────────────────
# 按优先级从高到低尝试查找可用的 Python 3.11+ 解释器
find_python() {
    for cmd in python3.13 python3.12 python3.11 python3 python; do
        # command -v 检查命令是否存在，&>/dev/null 抑制输出
        if command -v "$cmd" &>/dev/null; then
            local ver
            # 获取 Python 版本元组
            ver=$("$cmd" -c 'import sys; print(sys.version_info[:2])' 2>/dev/null) || continue
            # (3, 11) style tuple comparison
            # 检查版本是否 >= 3.11，满足则输出命令名并返回成功
            if "$cmd" -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)' 2>/dev/null; then
                echo "$cmd"
                return 0
            fi
        fi
    done
    # 未找到符合要求的 Python，返回失败
    return 1
}

# ── Main ──────────────────────────────────────────────────────────────────────
main() {
    # 打印安装横幅
    printf "\n${BOLD}╔══════════════════════════════════════════╗${RESET}\n"
    printf   "${BOLD}║        cc-mini  installer                ║${RESET}\n"
    printf   "${BOLD}╚══════════════════════════════════════════╝${RESET}\n\n"

    # 1. Check dependencies
    # 检查 git 是否安装
    command -v git &>/dev/null || die "git is required but not found. Please install git first."

    # 查找 Python 3.11+，找不到则报错退出并给出安装建议
    PYTHON=$(find_python) || die "Python 3.11+ is required but not found.
  Install it with:  sudo apt install python3.11   (Debian/Ubuntu)
                    brew install python@3.11       (macOS)"

    # 获取并显示 Python 完整版本号
    PY_VER=$("$PYTHON" -c 'import sys; v=sys.version_info; print(f"{v.major}.{v.minor}.{v.micro}")')
    info "Using Python ${PY_VER} (${PYTHON})"

    # 2. Clone or update repo
    # 如果安装目录已存在 .git，说明之前安装过，执行更新
    if [[ -d "$INSTALL_DIR/.git" ]]; then
        info "Updating existing installation at ${INSTALL_DIR} ..."
        # fetch 最新代码
        git -C "$INSTALL_DIR" fetch --quiet origin
        # 硬重置到远程分支最新提交
        git -C "$INSTALL_DIR" reset --hard "origin/${BRANCH}" --quiet
    else
        # 首次安装：清除可能存在的残余目录，浅克隆（depth 1 只下载最新提交）
        info "Cloning cc-mini into ${INSTALL_DIR} ..."
        rm -rf "$INSTALL_DIR"
        git clone --depth 1 --branch "$BRANCH" "$REPO" "$INSTALL_DIR" --quiet
    fi

    # 3. Install into a dedicated venv inside INSTALL_DIR
    # 在安装目录内创建独立的虚拟环境，避免污染系统 Python
    VENV_DIR="$INSTALL_DIR/.venv"
    if [[ ! -d "$VENV_DIR" ]]; then
        info "Creating virtual environment ..."
        "$PYTHON" -m venv "$VENV_DIR"
    fi

    # 使用 venv 内的 pip 升级 pip 自身，然后以 editable 模式安装项目
    info "Installing dependencies ..."
    "$VENV_DIR/bin/pip" install --quiet --upgrade pip
    "$VENV_DIR/bin/pip" install --quiet -e "$INSTALL_DIR"

    # 两个不同路径的 cc-mini：
    # 文件	位置	作用
    # Launcher	~/.local/bin/cc-mini	用户直接调用的"跳板"脚本
    # 真正的入口	~/.cc-mini/.venv/bin/cc-mini	venv 内 pip 生成的入口点
    # 生成的 Launcher 内容是：
    # #!/usr/bin/env bash
    # exec /home/hkx/.cc-mini/.venv/bin/cc-mini "$@"
    # 调用链：
    # 用户输入 cc-mini
    #     ↓
    # ~/.local/bin/cc-mini          ← Launcher（这段代码生成的）
    #     ↓ exec 转发
    # ~/.cc-mini/.venv/bin/cc-mini  ← venv 里 pip install 生成的 Python 入口点
    #     ↓ import
    # ~/.cc-mini/src/core/main.py   ← 真正的代码
    # 为什么需要这个跳板？因为 venv 里的路径（~/.cc-mini/.venv/bin/）通常不在用户的 PATH 中，而 ~/.local/bin/ 是 Linux 上用户级命令的标准位置，
    # 大多已在 PATH 里。Launcher 做的事就是把调用"转发"到 venv 内部。

    # 4. Create a launcher script in ~/.local/bin (no sudo needed)
    # 创建一个启动脚本到用户的 bin 目录，这样不需要 sudo 就能全局使用
    BIN_DIR="${CC_MINI_BIN_DIR:-$HOME/.local/bin}"
    mkdir -p "$BIN_DIR"
    LAUNCHER="$BIN_DIR/cc-mini"

    # 生成启动脚本：调用 venv 内的 cc-mini 入口点，透传所有参数
    cat > "$LAUNCHER" <<EOF
#!/usr/bin/env bash
exec "${VENV_DIR}/bin/cc-mini" "\$@"
EOF
    # 赋予执行权限
    chmod +x "$LAUNCHER"

    # 5. PATH advice
    # 打印安装成功信息
    printf "\n"
    success "cc-mini installed successfully!"
    printf "\n"

    # 检查 BIN_DIR 是否在 PATH 中，不在则提示用户添加
    if ! echo "$PATH" | tr ':' '\n' | grep -qx "$BIN_DIR"; then
        warn "${BIN_DIR} is not in your PATH."
        printf "  Add it by running one of:\n\n"
        printf "    ${BOLD}echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.bashrc && source ~/.bashrc${RESET}\n"
        printf "    ${BOLD}echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.zshrc  && source ~/.zshrc${RESET}\n\n"
    else
        # 已在 PATH 中，直接提示运行
        printf "  Run:  ${BOLD}cc-mini${RESET}\n\n"
    fi

    # 提示用户设置 API Key
    printf "  Set your API key first:\n"
    printf "    ${BOLD}export ANTHROPIC_API_KEY=sk-ant-...${RESET}\n\n"
    # 显示安装路径信息
    printf "  Installed to:  ${CYAN}${INSTALL_DIR}${RESET}\n"
    printf "  Launcher:      ${CYAN}${LAUNCHER}${RESET}\n\n"
}

# 执行 main 函数，$@ 透传命令行参数
main "$@"

# 两者都表示"所有参数"，区别在加双引号时的行为：

# 写法	展开结果
# "$*"	所有参数合并成一个字符串："arg1 arg2 arg3"
# "$@"	每个参数保持独立："arg1" "arg2" "arg3"
# 示例，假设传入参数是 hello "world foo" bar：

# printf与echo的区别：
# 主要区别：
# echo	printf
# 可移植性	不同系统行为不一致	POSIX 标准，行为统一
# 换行	默认自动加换行	不自动加换行，需手动 \n
# 转义符	有的系统需要 -e 才解析 \n	始终解析转义符
# 格式化	不支持	支持 %s、%d 等格式占位符
# 颜色输出	echo -e "\033[31mred\033[0m" 有兼容问题	printf "\033[31mred\033[0m" 可靠

# # echo — 简单输出
# echo "hello"          # 自动换行
# echo -e "\033[31m"    # -e 在某些系统不支持（如 macOS 默认 sh）

# # printf — 精确控制
# printf "%s\n" "hello"           # 手动换行
# printf "\033[31m%s\033[0m\n" "red text"  # 颜色可靠
# printf "name: %s, age: %d\n" "Tom" 25   # 格式化
# 这就是为什么 install.sh 中全用 printf 而不用 echo——需要输出颜色转义码，printf 在所有 shell 环境下行为一致。