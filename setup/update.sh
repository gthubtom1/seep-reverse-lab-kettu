#!/usr/bin/env bash
# 默认和 --check 仅查询本地状态。原作者固定提交比对交由维护流程。
# 只有 --reinstall-local（兼容 --no-pull）使用当前目录执行重装。

set -u
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
VERSION_FILE="$ROOT/VERSION"
GREEN="\033[1;32m"; RED="\033[1;31m"; YELLOW="\033[1;33m"
CYAN="\033[1;36m"; WHITE="\033[1;37m"; GRAY="\033[0;37m"; RESET="\033[0m"

DRY_RUN=0; REINSTALL_LOCAL=0; SKIP_VERIFY=0; CHECK_ONLY=0
WITH_TOOLS=0; SKIP_CAPABILITIES=0; CAP_ONLY=0
WARNINGS=()
FAILURES=()
EXIT_CODE=0

for arg in "$@"; do
    case "$arg" in
        --dry-run)           DRY_RUN=1 ;;
        --reinstall-local|--no-pull) REINSTALL_LOCAL=1 ;;
        --check)             CHECK_ONLY=1 ;;
        --skip-verify)       SKIP_VERIFY=1 ;;
        --with-tools)        WITH_TOOLS=1 ;;
        --skip-capabilities) SKIP_CAPABILITIES=1 ;;
        --check-capabilities) CAP_ONLY=1 ;;
        -h|--help)
            echo "用法: $0 [--check | --reinstall-local] [--dry-run]"
            echo "默认和 --check 仅查询本地状态。原作者固定提交比对请交由维护者使用 fork/check.py。"
            echo "--reinstall-local（兼容 --no-pull）使用当前目录重装。"
            echo "--check-capabilities 兼容旧参数，报告未测并返回 1。"
            echo "重装选项: --skip-verify --with-tools --skip-capabilities"
            exit 0 ;;
        *) echo "未知参数: $arg" >&2; exit 2 ;;
    esac
done

step()  { echo -e "\n${CYAN}>>> $1${RESET}"; }
ok()    { echo -e "    ${GREEN}[OK]${RESET} $1"; }
warn()  { echo -e "    ${YELLOW}[!!]${RESET} $1"; WARNINGS+=("$1"); }
info()  { echo -e "    ${GRAY}[..]${RESET} $1"; }
fail()  { echo -e "    ${RED}[FAIL]${RESET} $1"; }

run_agent_script() {
    SEEP_AGENT_DIR="$AGENT_DIR" PI_CODING_AGENT_DIR="$AGENT_DIR" bash "$@"
}

record_failure() {
    local code="$2"
    FAILURES+=("$1 (exit $code)")
    [ "$EXIT_CODE" -ne 0 ] || EXIT_CODE="$code"
}

get_version() {
    if [ -f "$VERSION_FILE" ]; then
        tr -d '[:space:]' < "$VERSION_FILE"
    else
        echo "unknown"
    fi
}

# 用 python3 安全解析 mcp.json 的服务名（不存在则输出空）
mcp_keys() {
    [ -f "$MCP_JSON" ] || return 0
    local py=""
    command -v python3 >/dev/null 2>&1 && py="python3"
    [ -z "$py" ] && command -v python >/dev/null 2>&1 && py="python"
    [ -z "$py" ] && return 1
    "$py" - "$MCP_JSON" <<'PY' 2>/dev/null
import json, sys, io
raw = io.open(sys.argv[1], encoding="utf-8-sig").read()
d = json.loads(raw)
keys = list((d.get("mcpServers") or {}).keys())
print("\n".join(keys))
PY
}

show_local_status() {
    if [ ! -e "$ROOT/.git" ]; then
        info '非 Git 目录（可能为 ZIP），仅显示本地版本。'
        return 0
    fi

    # 只看本地引用，禁用可选索引写入和按需取回对象。
    local status line head='' tracked=0 dirty=0
    status="$(GIT_ALLOW_PROTOCOL=none GIT_NO_LAZY_FETCH=1 \
        git --no-optional-locks -c core.fsmonitor=false -C "$ROOT" \
        status --porcelain=v2 --branch --ahead-behind --untracked-files=normal)" || return $?
    while IFS= read -r line; do
        if [[ $line == '# branch.oid '* ]]; then
            head="${line#\# branch.oid }"
        elif [[ $line =~ ^#\ branch\.ab\ \+([0-9]+)\ -([0-9]+)$ ]]; then
            tracked=1
            info "相对本地跟踪引用：领先 ${BASH_REMATCH[1]}，落后 ${BASH_REMATCH[2]}"
            if (( BASH_REMATCH[1] > 0 && BASH_REMATCH[2] > 0 )); then info '历史已分叉。'; fi
        elif [[ $line != '# '* ]]; then
            dirty=1
        fi
    done <<< "$status"
    if [ -z "$head" ]; then fail '无法确认本地 Git 状态'; return 1; fi
    info "本地 HEAD：$head"
    if [ "$tracked" = 0 ]; then info '无可用跟踪引用。'; fi
    if [ "$dirty" = 1 ]; then info '工作树有本地改动。'; fi
}

if [ "$DRY_RUN" = 1 ]; then
    info '[DRY RUN] 仅预演。'
    if [ "$CAP_ONLY" = 1 ]; then
        info '--check-capabilities 未测：原操作需要联网下载，已跳过。'
    elif [ "$REINSTALL_LOCAL" = 1 ] && [ "$CHECK_ONLY" = 0 ]; then
        info '使用当前目录执行本地重装，核对服务名和文件存在性。'
        if [ "$SKIP_VERIFY" = 1 ]; then info '跳过自检（--skip-verify）'; else info '运行自检。'; fi
    else
        info '仅查询本地版本和工作树。'
    fi
    exit 0
fi
if [ "$CAP_ONLY" = 1 ]; then fail '--check-capabilities 未测：原操作需要联网下载，已跳过。'; exit 1; fi
if [ "$CHECK_ONLY" = 1 ] && [ "$REINSTALL_LOCAL" = 1 ]; then
    fail '--check 与 --reinstall-local / --no-pull 互斥。'
    exit 2
fi
if (( !REINSTALL_LOCAL && (WITH_TOOLS || SKIP_VERIFY || SKIP_CAPABILITIES) )); then
    fail '重装选项需要显式指定 --reinstall-local 或 --no-pull。'
    exit 2
fi

VERSION="$(get_version)" || exit $?
[ -n "$VERSION" ] || VERSION=unknown
info "本地版本：$VERSION"
if [ "$REINSTALL_LOCAL" = 0 ]; then
    info '仅查询本地状态，来源未确认。原作者跟踪请交由维护者确认来源，手动固定完整提交后用 fork/check.py 只读比对。'
    info '确认使用当前目录重装时，显式指定 --reinstall-local（兼容 --no-pull）。'
    show_local_status
    exit $?
fi

step '1/6  本地重装，使用当前目录内容'
AGENT_DIR="${SEEP_AGENT_DIR:-${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}}"
# 固定调用者的相对路径（兼容 Git Bash 盘符）。
case "$AGENT_DIR" in
    /*|[A-Za-z]:[/\\]*|\\\\*) ;;
    *) AGENT_DIR="$PWD/$AGENT_DIR" ;;
esac
CHANGELOG_FILE="$ROOT/CHANGELOG.md"
MCP_JSON="$AGENT_DIR/mcp.json"

BEFORE_KEYS="$(mcp_keys)" || { fail "无法读取更新前的 mcp.json"; exit 1; }
info "更新前 mcp.json 中的 MCP 服务: $(if [ -n "$BEFORE_KEYS" ]; then echo "$BEFORE_KEYS" | tr '\n' ' '; else echo '（无）'; fi)"
info "重装后检查 models.json 是否存在"

step '2/6  本地版本说明'

if [ -f "$CHANGELOG_FILE" ]; then
    echo -e "\n  ${YELLOW}---------- 本地版本摘要 ----------${RESET}"
    awk '/^##[[:space:]]*\[/{n++; if(n==2) exit} n>=1{print "  " $0}' "$CHANGELOG_FILE" | head -60
    echo -e "  ${YELLOW}--------------------------------------${RESET}\n"
fi

# ------------------------------------------------------------------ 3. 同步
step "3/6  执行幂等增量同步（自动备份 + 保护自定义配置）"

INSTALL_ARGS=("$SCRIPT_DIR/install.sh")
[ "$WITH_TOOLS" = 1 ] && INSTALL_ARGS+=("--with-tools")
[ "$SKIP_CAPABILITIES" = 1 ] && INSTALL_ARGS+=("--skip-capabilities")
if run_agent_script "${INSTALL_ARGS[@]}"; then
    ok "增量同步完成"
else
    record_failure "install.sh" "$?"
    warn "install.sh 返回非零，部分步骤可能未完成，请查看上方输出"
fi

# ------------------------------------------------------------------ 4. 校验
step "4/6  核对服务名和文件存在性"

AFTER_KEYS="$(mcp_keys)" || { fail "无法读取更新后的 mcp.json"; exit 1; }
LOST=""
if [ -n "$BEFORE_KEYS" ]; then
    while IFS= read -r k; do
        [ -z "$k" ] && continue
        echo "$AFTER_KEYS" | grep -Fqx -- "$k" || LOST="$LOST $k"
    done <<< "$BEFORE_KEYS"
fi

if [ -n "$LOST" ]; then
    record_failure "mcp-preservation" 1
    fail "检测到自定义 MCP 服务丢失:$LOST"
    info "请从备份目录恢复：$AGENT_DIR/backup-*/mcp.json"
else
    ok "原有服务名无缺失（当前共 $(if [ -n "$AFTER_KEYS" ]; then echo "$AFTER_KEYS" | wc -l | tr -d ' '; else echo 0; fi) 个）"
fi

if [ -f "$AGENT_DIR/models.json" ]; then
    info "models.json 存在，未比对文件内容。"
else
    info "未发现 models.json"
fi

# ------------------------------------------------------------------ 5. 自检
if [ "$SKIP_VERIFY" = 0 ]; then
    step "5/6  官方基准自检"
    if run_agent_script "$SCRIPT_DIR/verify.sh"; then
        ok "自检脚本返回 0"
    else
        record_failure "verify.sh" "$?"
        warn "自检存在未通过项，请查看上方红色标记"
    fi
else
    step "5/6  官方基准自检（已跳过 --skip-verify）"
fi

# ------------------------------------------------------------------ 6. 报告
step "6/6  本地重装报告"

echo -e "\n${WHITE}================================================================================${RESET}"
if [ "$EXIT_CODE" -eq 0 ]; then
    echo -e "  ${GREEN}本地重装完成：v$VERSION${RESET}"
else
    fail "本地重装未完全成功: ${FAILURES[*]}"
fi
echo -e "${WHITE}================================================================================${RESET}"

if [ "${#WARNINGS[@]}" -gt 0 ]; then
    echo -e "  ${YELLOW}关注项:${RESET}"
    for w in "${WARNINGS[@]}"; do echo -e "    ${YELLOW}-${RESET} $w"; done
    echo
fi

exit "$EXIT_CODE"
