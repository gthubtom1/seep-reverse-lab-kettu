# INSTALL-AGENT — 换机装机契约（给 AI 智能体读，不需要问人）

> 这份文件是**唯一入口**：换一台电脑、路径全变、盘符不同，照这里做即可。
> 人类看 `INSTALL-KETTU.md`；智能体看本文件。两者冲突时以本文件为准。

## 0. 先看这一张决策表

| 探测结果 | 动作 |
|---|---|
| Windows + Kettu 已装 | 走本文件的 Kettu 路线（默认） |
| 只有 Pi、没有 Kettu | 走 `setup/install.ps1`（Pi 路线），装完跑 `setup/verify.ps1` |
| Linux / macOS | 走 `setup/install.sh`；**未实测**，装完必须逐项验证并如实报告 |
| 找到 IDA（PATH 或常见目录） | 安装器自动探测并注册 `seep-ida`（idalib 无界面），不需要 `-IdaRoot` |
| 没找到 IDA | 自动跳过 `seep-ida`；不要为它停下，其余照装 |
| 找到 Ghidra / x64dbg 目录 | 自动并入 `ghidra` / `x64dbg` 两个 MCP |
| 没找到 | 跳过这两个 MCP，不影响其余 4 个 |
| 工具仓不在默认位置 | 用 `-ToolsDir <绝对路径>`，或在安装前设 `SEEP_TOOLS_DIR` |
| 缺 Python 3.11+ / Node 20+ | 先装前置，再继续；不要用旧版本硬装 |

## 1. 前置（一条命令核对）

```powershell
git --version; python --version; node --version; (Get-Command pi -ErrorAction SilentlyContinue).Source
```

要求：Git 任意近期版本；**Python ≥ 3.11**；**Node ≥ 20**（js-reverse 要 `^20.19 || ^22.12 || >=23`）；Kettu 已启动过一次。

## 2. 克隆（路径由你定，不要克隆进维护仓）

```powershell
git clone https://github.com/gthubtom1/seep-reverse-lab-kettu.git <部署仓路径>
cd <部署仓路径>
```

- 推荐 `<系统盘>:\Seep-Deploy`；路径不要带空格，不要放在 `D:\Project\...` 这类维护目录里。
- 直连 GitHub 断流时加代理：`git -c http.proxy=http://127.0.0.1:<端口> clone ...`。
- 仓库自带离线归档（约 545 MB / 4989 文件），**装的过程不需要联网**；克隆本身需要。

## 3. 工具仓（可选，但决定 6 个 MCP 里有几个）

```powershell
$env:SEEP_TOOLS_DIR = '<你的工具目录>'   # 例：D:\Tools；不设则 Windows 默认 D:/Tools
```

- 安装器把该目录写入部署仓 `.seep-tools-dir`（不进 Git），MCP 启动时读它；不写用户环境变量。
- Ghidra、x64dbg、IDA 放在这个目录下（或任意位置，安装器会探测 IDA，Ghidra/x64dbg 按 `{tools}` 探测）。
- 免费工具补装：`python -I setup/ensure-tools.py --missing --apply`（装完不会自动扫库存，避免噪声）。
- 登记库存：`python -I <agent>/seep-inventory/tool_inventory.py --data-root <agent> scan <工具目录>`
- 付费项（Burp 等）只报告，不代装。

## 4. 安装（一条命令，参数按上表）

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup\kettu-bot\install-kettu-bot.ps1 `
  -ToolsDir "<工具目录>"            # 可选；已设 SEEP_TOOLS_DIR 可省
```

可选参数：`-SkipDeps`（跳过离线包解压与 JS 构建）、`-SkipSkills`、`-SkipIda`、`-SkipInventory`、`-AgentDir`、`-SharedSkillsDir`、`-StateRoot`、`-IdaRoot`（覆盖自动探测）。

安装器会做：Python/Node 探测与依赖校验 → 生成 6 个服务的清单 → 合并 Pi `mcp.json`（保留用户条目）→ x64dbg 插件部署+回环配置+登录自启 → IDA 自动探测 + `idapro` 轮子 → 复制共享技能 → 写收据与 `install-summary.json` → 对 `ghidra`/`x64dbg` 发一次 `initialize` 冒烟。

**失败即停的条件**：JSON 损坏、同名条目归属冲突、依赖归档损坏、Python 导入 `mcp` 失败。遇到时按报错路径修，不要绕过。

## 5. Kettu 登记（智能体自己调工具，不要让人手抄）

安装器生成 `<StateRoot>/state/kettu-mcp-add.json`（形如 `{"seep": {...}, "ghidra": {...}}`）。逐条调用 Kettu 的 `add_mcp_server`：

- `name` = 键名
- `config` = 该键的值（JSON 字符串）
- `agents` = `["claude-code","codex","opencode","antigravity"]`（不要加 `pi`，Pi 走自己的 `mcp.json`）

首次登记或服务 spec 变更后，Kettu 会把工具**扣住等你点一次接受**（`read_mcp_server` 会显示 `held back until the user accepts`）。这是 Kettu 的安全确认，无法用 API 跳过；**只需一次点击**，之后不需要任何人工操作。

## 6. Bot 与角色

1. 若 Bot 不存在：用 `create_bot`，`handle=seep-orig`，`roleMarkdown` = 本仓 `setup/kettu-bot/bot-role.md` 全文，`grants` 给目标项目写权限。
2. 若已存在：`powershell -File .\setup\kettu-bot\sync-role.ps1 -BotHandle seep-orig`（写不了 `bots` 目录就 `-PrintRole` 输出，粘到角色框）。
3. 角色里写死了派活规则：**碰目标的活，子会话 prompt 第一行必须是 `lab：`**；纯工程活不加。
4. 角色改动要**新开一轮 Bot 会话**才生效。

## 7. 验收（全绿才算装完，逐项给数字）

```powershell
python -IB fork/accept.py                 # 期望退出 0，384 项
python -IB fork/check.py --local HEAD     # 期望退出 10（本地台账，0 漏登）
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup\verify.ps1 -Detailed   # 期望 0，READY
Get-Content <StateRoot>\state\mcp-smoke.json    # 每个服务 exit=0
```

再各真调一次（不是看配置）：

| 服务 | 探针 |
|---|---|
| `ghidra` | `list_project_binaries`（目标由 `<tools>/ghidra_target.txt` 指定） |
| `x64dbg` | `GetDebugState`（需要调试器在跑；代理会自动拉起） |
| `seep-ida` | `idb_open(input_path=...)` → 之后 `database=<session_id>`（不开 IDA 窗口） |
| `seep` | `seep_status`（READY 数、MISSING 应为 0） |
| `seep-js-reverse` | `select_page` |
| `seep-playwright` | `browser_tabs` |

## 8. 换机常见差异与处理

| 现象 | 处理 |
|---|---|
| 盘符不同 / 路径不同 | 全部参数都接受绝对路径；不要手改仓库内脚本 |
| `D:/Tools` 不存在 | 用 `-ToolsDir` 或 `SEEP_TOOLS_DIR`；安装器失败时先看这条 |
| Ghidra 换目标 | 改 `<tools>/ghidra_target.txt`，**新开会话**（服务按目标分端口，不会串旧目标） |
| IDA 没装 / 版本 < 9.0（无 idalib） | 自动跳过；不要回退 GUI 插件方案 |
| 中文控制台 GBK 报错 | 相关脚本已强制 UTF-8；仍报错就贴原文，不要改编码绕过 |
| 端口占用（ghidra 8000+ / x64dbg 9094） | 关掉冲突进程；ghidra 端口按目标哈希自动偏移 |
| Kettu 显示工具被扣 | 在 Kettu 服务页点一次接受（spec 变更后的正常确认） |
| 装完 `fork/accept.py` 非 0 | 先 `git status`：工作区必须干净，否则验收会按脏树失败 |

## 9. 装完必须回报的事实

`repo_root`、`agent_dir`、`shared_skills_dir`、`python`、`node`、`mcp_services`（实际几个）、`tool_inventory` 条数、`accept.py` 退出码、`check.py` 退出码、`verify.ps1` 退出码、每个 MCP 冒烟结果、未测项。缺一项就写“未测”，不要写“应该没问题”。
