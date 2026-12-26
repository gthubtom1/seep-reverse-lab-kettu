#!/usr/bin/env bash
# ============================================================================
#  Seep 逆向工程工作台 —— 一键卸载 (Linux / macOS)
# ============================================================================
#  设计原则：只移除工作台自己装的东西，绝不碰你的数据。
#
#  有安装收据时，仅通过收据助手预览、备份并移除匹配项。
#  无安装收据时无法确认归属，预演和执行均保留所有文件、配置和备份。
#  --purge 和 --keep-lab-flag 仅供旧命令兼容。
#
#  用法：
#    ./setup/uninstall.sh --dry-run
#    ./setup/uninstall.sh
#    ./setup/uninstall.sh --yes --keep-skills
#    ./setup/uninstall.sh --restore "$HOME/.pi/agent/backup-uninstall-20261011-120000"
# ============================================================================
set -uo pipefail

DRY_RUN=0; ASSUME_YES=0
KEEP_SKILLS=0; KEEP_PROMPTS=0; KEEP_MCP=0; KEEP_PACKAGES=0
RESTORE=""

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run|-n)     DRY_RUN=1 ;;
        --yes|-y)         ASSUME_YES=1 ;;
        --keep-skills)    KEEP_SKILLS=1 ;;
        --keep-prompts)   KEEP_PROMPTS=1 ;;
        --keep-mcp)       KEEP_MCP=1 ;;
        --keep-packages)  KEEP_PACKAGES=1 ;;
        --keep-lab-flag|--purge) : ;;
        --restore)
            if [ $# -lt 2 ] || [[ ! $2 =~ [^[:space:]] ]]; then
                echo '--restore 需要备份目录' >&2
                exit 2
            fi
            shift; RESTORE="$1" ;;
        -h|--help)
            sed -n '2,/^set -uo pipefail/{ /^#/p; }' "$0" | sed 's/^# \{0,1\}//'
            exit 0 ;;
        *) echo "未知参数: $1（用 --help 查看用法）" >&2; exit 2 ;;
    esac
    shift
done

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname "${BASH_SOURCE[0]}")" && pwd)" || exit 1

# 在子 shell 中固定调用时的路径，保留恢复到尚未创建的 Agent 目录的能力。
safe_directory() {
    local path="$1"
    [[ $path =~ [^[:space:]] && $path != *$'\n'* ]] || return 1
    case "$path" in
        /|\\|[A-Za-z]:|[A-Za-z]:[/\\]) return 1 ;;
        /*|[A-Za-z]:[/\\]*|\\\\*) ;;
        *) path="$PWD/$path" ;;
    esac
    if [ -d "$path" ]; then
        path="$(cd -P -- "$path" && pwd -P)" || return 1
    elif [ -e "$path" ]; then
        return 1
    fi
    [[ -n $path && ! $path =~ ^([A-Za-z]:)?/+$ ]] || return 1
    case "$OSTYPE" in
        msys*|cygwin*)
            [[ $path =~ ^/[A-Za-z]/?$ || $path =~ ^//[^/]+/[^/]+/?$ ]] && return 1 ;;
    esac
    printf '%s\n' "$path"
}

AGENT_DIR="${SEEP_AGENT_DIR:-${PI_CODING_AGENT_DIR:-}}"
if [ -z "$AGENT_DIR" ]; then
    [[ ${HOME:-} =~ [^[:space:]] ]] || { echo '无法确定用户目录' >&2; exit 1; }
    AGENT_DIR="$HOME/.pi/agent"
fi
AGENT_DIR="$(safe_directory "$AGENT_DIR")" || { echo 'Agent 目录无效或指向根目录' >&2; exit 1; }

# Git Bash 对含括号的参数可能跳过路径转换。显式给本机 Python 传绝对路径。
python_path() {
    case "$OSTYPE" in
        msys*|cygwin*) cygpath -m -- "$1" ;;
        *) printf '%s\n' "$1" ;;
    esac
}
CONFIG_DIR="$(python_path "$AGENT_DIR")" || exit 1
HELPER="$(python_path "$SCRIPT_DIR/install_receipt.py")" || exit 1

if [ -t 1 ]; then
    RED=$'\033[1;31m'; GREEN=$'\033[1;32m'; YELLOW=$'\033[1;33m'
    CYAN=$'\033[1;36m'; GRAY=$'\033[0;37m'; MAGENTA=$'\033[1;35m'; RESET=$'\033[0m'
else
    RED=''; GREEN=''; YELLOW=''; CYAN=''; GRAY=''; MAGENTA=''; RESET=''
fi

step()  { echo -e "\n${CYAN}>>> $*${RESET}"; }
ok()    { echo -e "    ${GREEN}[OK]${RESET} $*"; }
warn()  { echo -e "    ${YELLOW}[!!]${RESET} $*"; }
info()  { echo -e "    ${GRAY}[..]${RESET} $*"; }
fail()  { echo -e "    ${RED}[FAIL]${RESET} $*"; }

# ===========================================================================
# 模式 A：从备份恢复
# ===========================================================================
info "Agent 目录: $AGENT_DIR"
if [ -n "$RESTORE" ]; then
    echo -e "\n${MAGENTA}╔══════════════════════════════════════════════════════════════╗${RESET}"
    echo -e "${MAGENTA}║   Seep Lab —— 从备份恢复                                   ║${RESET}"
    echo -e "${MAGENTA}╚══════════════════════════════════════════════════════════════╝${RESET}"

    if [ -L "${RESTORE%/}" ]; then fail '备份目录不能是链接'; exit 1; fi
    RESTORE="$(safe_directory "$RESTORE")" || { fail '备份目录无效或指向根目录'; exit 1; }
    if [ ! -d "$RESTORE" ]; then fail "备份目录不存在: $RESTORE"; exit 1; fi

    JOURNAL="$RESTORE/.seep-recovery.json"
    if [ -L "$JOURNAL" ] || [ -e "$JOURNAL" ]; then
        if [ -L "$JOURNAL" ] || [ ! -f "$JOURNAL" ]; then
            fail "恢复日志必须是普通文件: $JOURNAL"
            exit 1
        fi
        BACKUP="$(python_path "$RESTORE")" || exit 1
        RECOVER=(python -IB "$HELPER" recover --agent "$CONFIG_DIR" --backup "$BACKUP")
        [ "$DRY_RUN" = "1" ] || RECOVER+=(--apply)
        "${RECOVER[@]}"
        exit $?
    fi
    if [[ ${RESTORE##*/} =~ ^backup-(pi|uninstall|kettu-bot)-[0-9a-f]{12}$ ]]; then
        fail '新格式备份缺少 .seep-recovery.json，已停止恢复'
        exit 1
    fi

    step "1/2  扫描备份内容"
    info "备份目录: $RESTORE"
    COUNT=$(find "$RESTORE" -type f -print0 | tr -cd '\000' | wc -c | tr -d ' ') || exit 1
    info "文件数: $COUNT"

    step "2/2  恢复"
    RESTORED=0
    while IFS= read -r -d '' f; do
        rel="${f#"$RESTORE"/}"
        if [ "$DRY_RUN" = "1" ]; then
            info "将恢复: $rel"
            continue
        fi
        dst="$AGENT_DIR/$rel"
        mkdir -p "${dst%/*}" && cp "$f" "$dst" || { fail "恢复失败: $rel"; exit 1; }
        RESTORED=$((RESTORED+1))
    done < <(find "$RESTORE" -type f -print0)
    if [ "$DRY_RUN" = "1" ]; then
        warn '--dry-run 模式，未做任何修改'
        exit 0
    fi
    ok "已恢复 $RESTORED 个文件"
    info "请完全重启 Agent 会话后生效"
    exit 0
fi

# ===========================================================================
# 模式 B：卸载
# ===========================================================================
echo -e "\n${MAGENTA}╔══════════════════════════════════════════════════════════════╗${RESET}"
echo -e "${MAGENTA}║   Seep 逆向工程工作台 —— 一键卸载                             ║${RESET}"
echo -e "${MAGENTA}╚══════════════════════════════════════════════════════════════╝${RESET}"
[ "$DRY_RUN" = "1" ] && warn 'DRY-RUN 模式：只预览，不做任何修改'

confirm_uninstall() {
    local total="$1" ans
    if [ "$total" -eq 0 ]; then
        echo -e "\n${GREEN}[√] 没有符合移除条件的项目。${RESET}"
        exit 0
    fi

    if [ "$DRY_RUN" = "1" ]; then
        echo -e "\n${YELLOW}[DRY-RUN] 以上 $total 项将被移除，未做任何修改。${RESET}"
        info '去掉 --dry-run 参数即可真正执行'
        exit 0
    fi

    if [ "$ASSUME_YES" = "0" ]; then
        echo -e "\n${YELLOW}即将移除以上 $total 项。你的数据（模型凭据 / 自定义配置）不会被触碰。${RESET}"
        read -r -p '确认卸载？输入 yes 继续: ' ans || { info '已取消'; exit 0; }
        case "$ans" in yes|y|Y|YES) ;; *) info '已取消'; exit 0 ;; esac
    fi
}

# 只把助手输出当作预览文本。
RECEIPT="$AGENT_DIR/.seep-install-receipt.json"
if [ -L "$RECEIPT" ] || [ -e "$RECEIPT" ]; then
    if [ -L "$RECEIPT" ] || [ ! -f "$RECEIPT" ]; then
        fail "安装收据必须是普通文件: $RECEIPT"
        exit 1
    fi
    REMOVE=(python -IB "$HELPER" remove --agent "$CONFIG_DIR")
    [ "$KEEP_SKILLS" = "1" ] && REMOVE+=(--keep-skills)
    [ "$KEEP_PROMPTS" = "1" ] && REMOVE+=(--keep-prompts)
    [ "$KEEP_MCP" = "1" ] && REMOVE+=(--keep-mcp)
    [ "$KEEP_PACKAGES" = "1" ] && REMOVE+=(--keep-packages)

    step '按安装收据预览将要移除的内容'
    PREVIEW="$("${REMOVE[@]}")" || exit $?
    TOTAL=0
    while IFS= read -r item; do
        item="${item%$'\r'}"
        [ -n "$item" ] || continue
        printf '    %s\n' "$item"
        TOTAL=$((TOTAL + 1))
    done <<< "$PREVIEW"
    confirm_uninstall "$TOTAL"
    "${REMOVE[@]}" --apply
    exit $?
fi

info '无安装收据，无法确认归属，保留所有文件、配置和备份。'
exit 0
