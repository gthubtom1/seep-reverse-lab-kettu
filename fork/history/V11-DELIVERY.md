# V11 交付记录 · 2026-12-26

> **2026-12-27 更新**：本机已按用户要求**卸载并清空**（记录见 [../STATUS.md](../STATUS.md) 的“清理记录”）。本文是 2026-12-26 那次真机安装的实测证据，**不代表当前部署状态**；当前无任何部署。文末“追加”一节提到的 `seep-orig`（`bot-bf3d9563d33c`）已被删除，Bot 角色源仍在 `setup/kettu-bot/bot-role.md`，需要时用 `setup/kettu-bot/sync-role.ps1` 写回。

**结论：PASS（本机真机安装 + 离线全量验收均通过）。** 依据 V11 交接词的 C1–C6。
本记录只覆盖一次真机安装与一次全量离线验收；原生 Linux/macOS、远端推送、旧环境卸载不在本次范围内。

| 对象 | 值 |
| --- | --- |
| 交付提交（main） | `6e9f1707cac7`（合并提交，第一父 `5f66077`，第二父 `f06e2c1`） |
| 上一离线候选 | `3dcdeeb`（`delivery/seep-v10-local`） |
| 标签 | `v1.0.0-1.15.0-20261226` |
| 分叉起点 B | `441e0f352266cd25be74bfb33ee6cc1b399372f9` |
| 上游目标 U / 合并结果 R | 均无（未指定原作者目标，`last_accepted_upstream` 保持 null） |
| 本机部署根 | `D:\Project\seep-reverse-lab-kettu`（Pi `%USERPROFILE%\.pi\agent`，共享技能 `%USERPROFILE%\.agents\skills`） |

## 本次修复（2 个提交）

| 提交 | 编号 | 内容 |
| --- | --- | --- |
| `c01ce77` | #09 | 新增并提交 `Tool/mcp/mcp.json.template`（`seep` / `js-reverse` / `playwright` 三个受管条目 + `<SEEP_ROOT>`、`<SEEP_PYTHON>` 占位符），修复干净检出时 Bash 入口默认模板必然缺失；两份安装说明同步改写，字节一致 |
| `f06e2c1` | #16 | 依赖完整性核对中，仅开发依赖（`dev: true` 且非 optional）允许整目录不带根 `package.json`，存在时仍按锁定版本核对。修正 `chrome-devtools-frontend`（Chromium 源码树，无根 `package.json`）导致的真实归档误判 |

## C1 · 离线全量验收

```
cd D:\Project\seep-reverse-lab-kettu
python -IB fork/accept.py
```

退出码 **0**，`commit=6e9f1707cac7`，`dirty=false`，`state_changed=false`，`source_issues=[]`，`review=[]`。
16 组共 **384 项通过**，失败/跳过/超时均为 0。

台账自检 `python -IB fork/check.py --local HEAD --json` 退出 **10**（`inventory_only`），`unregistered`、`missing_registered`、`review` 均为空，44 个编号（V11 交付时点；最新计数见 fork/STATUS.md）。

## C2 · Bash 入口（临时根，干净流程）

```
SEEP_AGENT_DIR=D:/tmp/v11agent SEEP_PYTHON=D:/EXE/python/python.exe \
  bash setup/install.sh --skip-python --skip-capabilities --skip-dsh --non-interactive
```

退出码 **0**。目标根生成 `mcp.json`，受管条目 `seep` / `js-reverse` / `playwright` 三条，`seep` 的 `command` 为解释器绝对路径、`args` 为仓库内 `Tool/mcp/seep_mcp_server.py` 绝对路径；除 playwright 令牌占位符外无未展开占位符。
同时生成 `AGENTS.md`、`seep-system.md`、`extensions/`、`skills/` 与批次备份目录 `backup-pi-<批次>`。

## C3 · 真机安装（Pi + 共享技能 + Kettu 入口）

安装前备份：`%USERPROFILE%\.pi\agent\backup-v11-20261226-223845`（Pi 配置/扩展/库存 + 整个共享技能目录 + Kettu state + Kettu settings）。

```
powershell -NoProfile -ExecutionPolicy Bypass -File ./setup/kettu-bot/install-kettu-bot.ps1 \
  -IdaRoot "D:/Tools/disasm/IDA Pro 9.3" -SkipDeps
```

退出码 **0**。

| 检查项 | 实测 |
| --- | --- |
| Pi 提示词 | `seep-system.md` 已更新；`AGENTS.md` 含库存入口与超时约定块 |
| Pi 扩展 | `security-audit-interceptor.ts`、`load-system-prompt.ts`、`cmd-guard/` |
| Pi 收据 | `%USERPROFILE%\.pi\agent\.seep-install-receipt.json` |
| 共享技能 | 10 个 SEEP 技能目录 + `%USERPROFILE%\.agents\skills\.seep-install-receipt.json` |
| Pi `mcp.json` | 4 组：`seep`、`seep-js-reverse`、`seep-playwright`、`seep-ida`，路径全部指向交付目录（非任何 `.wt-*` 临时树） |
| Kettu 登记 | `state/kettu-mcp-add.json`（4 组），`state/install-summary.json` 已更新 |
| 库存脚本 | `%USERPROFILE%\.pi\agent\seep-inventory\tool_inventory.py` |

共享技能冲突处置：目标目录原有 10 个同名目录属于无收据的旧安装，经逐文件 SHA-256 比对**与仓库源完全一致**（112/8/1/65/3/13/3/15/11/17 个文件，0 缺失 0 差异），已整体移入 `backup-v11-20261226-223845/unmanaged-shared/` 后由安装器重新登记收据。未改动任何非 SEEP 的用户技能目录。

## C4 · 工具库存

```
python -I Tool/scripts/tool_inventory.py --data-root "%USERPROFILE%/.pi/agent" scan <目录> --verify
python -I Tool/scripts/tool_inventory.py --data-root "%USERPROFILE%/.pi/agent" list
```

`tools.json` 由空（`total: 0`）变为 **20 条**，`radare2`、`jadx`（含 `jadx-gui`、`jadx-1.5.6-all`）、`apktool` 均 `presence=present`。
`verification` 保持 `unverified`：脚本内建版本探针只对 `node`、`python` 生效，其余工具按设计只记录存在性与调用方式。
IDA 未作为独立库存条目登记（扫描 IDA 安装树会额外写入约 110 条内部可执行文件），其可用性由 MCP 服务 `seep-ida` 承担。

## C5 · 会话可见性

已核对：交付目录 `mcp.json` 4 组服务、Kettu 登记文件 4 组、当前 Kettu 会话的工具清单含 `mcp__seep*` 命名空间。
未做：重开 Pi 新会话与另起 Codex 会话逐项调用核验（本次在单一会话内执行，宿主重启不在自动化范围内）。按 #13 的约定，此项记为**未测**，不得据此宣称跨智能体已验证。

## 未测 / 未做

- 原生 Linux / macOS 安装实测；Git Bash 仅代表 Windows。
- 原作者目标提交 U、真实上游合并与三方比对；`last_accepted_upstream` 保持 `null`。
- 远端推送、旧私有部署卸载、个人配置替换（均需用户单独授权）。
- 真实 MCP 服务协议级调用；本次只核对登记、文件与可见定义。

## 回退

```powershell
# 代码回退（保留历史）
git revert -m 1 6e9f1707cac7
# 本机部署回退
python -IB setup/install_receipt.py recover --scope pi --agent "%USERPROFILE%\.pi\agent" --backup "<批次备份>"
# 或直接使用安装前备份
```

代码回退不等同于配置恢复；恢复前先核对备份目录与批次后缀。

## 追加 · Bot 角色与同步（R5）

交付后追加两个提交，不改引擎、不新增验收项：

| 提交 | 内容 |
| --- | --- |
| `88acd85` | 归档本记录并登记 `FORK-V11-DELIVERY` |
| `8b271bd` | 重写 `setup/kettu-bot/bot-role.md`（判权归属 → 判定点清单 → 三段式派活 → 措辞对照 → 模型路由 → 拒答攀登），新增 `setup/kettu-bot/sync-role.ps1` 并登记 `KETTU-ROLE-SYNC`；两份安装说明同步补一条角色同步步骤 |

角色同步实测：目标 `seep-orig`（`bot-bf3d9563d33c`），`ROLE.md` 97 行，只含一份 `<!-- seep:begin/end -->` 标记块，替换前备份 `ROLE.md.bak-20261226-231632`；重复运行输出"已是当前版本，未重写"。标签 `v1.0.1-1.15.0-20261226` 指向 `8b271bd`。
