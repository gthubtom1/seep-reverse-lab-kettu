# SEEP Reverse Lab — Kettu Bot（轻量版）

> 当前是否已部署、如何从零重装、文档地图，先看仓库根 `fork/STATUS.md`。
> **换机/新电脑由智能体安装时，读 `INSTALL-AGENT.md`（机器无关的装机契约），不要照本文件的固定盘符。**

## 先确认 Bot 和安装路线

核对目标 Bot 身份和智能体，再到安装时选定的 `-StateRoot` 下查 `<StateRoot>/state/install-summary.json`，`route` 应为 `kettu-bot-upstream-minimal`。默认根为 `%LOCALAPPDATA%\Seep\KettuBot\upstream-route`，缺少该环境变量时用 `%USERPROFILE%\.seep-kettu-upstream-route`。

按 `installed_at` 和 `state_root` 核实批次，用 `repo_root`、`agent_dir`、`shared_skills_dir` 定位仓库、Pi 和共享技能，用 `python`、`node` 核对运行环境。`mcp_add_file`、`shared_skills_manifest` 分别指向登记配置和技能清单（如有）。

本版摘要的 `config_generated` 表示生成了非空配置，`pi_merge` 表示已合并或保留原值，或本次跳过。`skipped_reasons` 记录跳过原因。`host_registration=not_checked` 和 `host_callable=not_tested` 分别表示宿主登记未核对、实际调用未测试。不能据写入结果推断宿主可用。

从 `5f66077` 起，摘要包含 `tool_inventory` 和 `pi_mcp`，当时即使服务为空也记录 Pi 路径。#05（`84f9ca4`）新增 `degraded` 和 `mcp_services`，缺字段时查对应文件和安装记录。

`v1/seep-workbench/current/bot/entry.json`、`resources.json` 和 `seep-kettu*` 属于旧私有部署，轻量版无需补装。若角色仍指向旧入口、摘要缺失或配置不符，保留现场，将版本、路线和脱敏后的差异反馈给维护者。不要复制旧备份或创建空文件来满足旧路径。

## 从零 / 换机 / 格式化后：五步

仓库自带离线二进制与依赖归档（克隆约 545 MB，4989 个文件），装的过程不需要联网下载依赖；需要联网的只有 Kettu 自身与可选工具安装。直连 GitHub 拉这么大的仓库容易断（实测直连 19 分钟失败、经本机 Clash 混合端口 7897 约 10 分钟成功）：克隆卡住时加 `git -c http.proxy=http://127.0.0.1:<端口> clone ...`，或改用仓库归档压缩包。

| 步骤 | 动作 |
| --- | --- |
| 0 | 前置：Git、**Python 3.11+**、**Node 20+**（js-reverse 要求 `^20.19 \|\| ^22.12 \|\| >=23`）；Kettu 已安装。以下克隆到**部署仓** `D:\Seep-Deploy`；开发仓 `D:\Project\seep-reverse-lab-kettu` 只做维护，不在那里安装。 |
| 1 | `git clone https://github.com/gthubtom1/seep-reverse-lab-kettu.git D:\Seep-Deploy` |
| 2 | `cd D:\Seep-Deploy`，然后 `powershell -NoProfile -ExecutionPolicy Bypass -File ./setup/kettu-bot/install-kettu-bot.ps1`。有 IDA 加 `-IdaRoot "<IDA 目录>"`，没有加 `-SkipIda`；要装到别的根就同时给 `-AgentDir`、`-SharedSkillsDir`、`-StateRoot`。 |
| 3 | 在 Kettu 里新建 Bot：名称头像随意，**handle 填 `seep-orig`**（也可用别的名字，后续用 `-BotHandle` 指过去）。没有建 Bot 的权限时，先跳过本步。 |
| 4 | `powershell -NoProfile -ExecutionPolicy Bypass -File ./setup/kettu-bot/sync-role.ps1 -BotHandle seep-orig`。脚本写不了 `bots` 目录时，改用 `-PrintRole` 输出角色正文，整段粘贴到 Bot 的角色说明框。 |
| 5 | 验收：`python -IB fork/accept.py` 退出 0（源码层）；`python -I <agent>/seep-inventory/tool_inventory.py --data-root <agent> list` 有 `radare2`/`jadx`/`apktool`；新开一个会话确认技能与 MCP 可见。 |

工具目录用 `-ToolsDir` 或 `SEEP_TOOLS_DIR` 指定；安装器会写入部署仓内 `.seep-tools-dir`（不进版本库），MCP 启动时读取。**不写用户环境变量**，避免测试或临时目录污染全局。

**套件说明（6 个 MCP 的来源）**：安装器探测到 Ghidra / x64dbg 目录后，自动把 `ghidra`、`x64dbg` 并入服务清单（Pi 的 `mcp.json` 与 Kettu 的 add 文件同源）。x64dbg 的 MCP 插件随仓库分发（`Tool/mcp/Tool/safe/x64dbg-mcp/`），安装器会复制到 `x64dbg\release\x64\plugins\`、生成回环配置并注册登录自启；Ghidra 首次使用前把目标路径写进 `D:\Tools\ghidra_target.txt`，**换目标后新开会话**（服务按目标分端口，不会串旧目标）。IDA 走 **idalib 无界面模式**：安装器装上 IDA 自带的 `idapro` 轮子并注册 `idalib_supervisor`，调用时自动拉起 worker，**不需要打开 IDA、不需要点插件**；用法是先 `idb_open`，之后每次调用带 `database=<session_id>`。

不需要联网的说明只对仓库内已有归档成立：`Tool/mcp/Tool/safe/*` 下的 `node_modules.zip`、`venv.zip` 与各 jar 已随仓库提交，安装器校验后直接解压并就地构建。

### 从旧部署升级：同名文件不会被自动接管

安装器按“收据”认定归属。对已存在、但没有收据的同名文件，它只做两件事：**内容与本次安装源逐字节相同则跳过（不登记）**，不同则**停止安装并保留现场**。后果是：如果机器上本来就装过这套东西（旧版、半旧版、或手工拷过），这次安装会“成功”，但收据条目为 0 —— 之后 `setup/uninstall.ps1` 预览不到任何可删项，且下一次仓库内容变化时会被判成 `unmanaged file conflict` 而装不动。

处理方式（本机已按此处理过一次）：先把这几个受管路径移走或删除（建议先整体备份）：`AGENTS.md`、`seep-system.md`、`extensions/`、`seep-inventory/`，然后重跑第 2 步。装完后 `<agent>\.seep-install-receipt.json` 应包含 19 条条目，`uninstall.ps1 -DryRun` 应能精确列出这 19 项。

## 新电脑安装与交接（#05、#07）

1. **准备安装**。`-AgentDir` 和 `-SharedSkillsDir` 分别默认指向 `%USERPROFILE%\.pi\agent` 和 `%USERPROFILE%\.agents\skills`。Pi 根目录依次采用显式 `-AgentDir`、`SEEP_AGENT_DIR`、`PI_CODING_AGENT_DIR`、默认目录。相对路径按启动目录解析，避免将 Pi、共享和状态根互相嵌套。脚本先检查现有的 Pi 配置。遇到损坏的 JSON、重复键、结构异常或同名服务的启动命令和参数有冲突时会停止。请核对报错文件与备份后再重试。确认版本和参数后，在仓库根运行以下命令。

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup\kettu-bot\install-kettu-bot.ps1
   ```

2. **核对参数与安装结果**

   - `-Python` 指定解释器，省略时自动探测。写入前检查 Python 3.11+ 和隔离启动，指定的解释器未通过检查即停止。缺 `mcp` 时默认调用 `setup/install-python.ps1`，补装或复检失败即停止。`-SkipDeps` 跳过补装、离线包解压和 JS 构建，仍做预检和导入检查。此时若导入失败，`degraded=true`，跳过 `seep` 服务，其他服务独立判断。
   - 默认校验三个离线归档的路径、文件内容和必要标记，只补缺项，遇到缺包、损坏或本地冲突即停。对依赖包清单核对 JSON 结构、重复键及版本格式；有适用的锁文件时按锁定版本检查必需包。没有锁文件不代表已验证版本匹配。旧构建按源码及配置文件时间检查；失败的新构建会隔离保留。`-SkipDeps` 时不验证归档或构建时效。Node 服务须有 Node、非空入口和依赖标记。`-IdaRoot` 优先于 `SEEP_IDA_ROOT`，目录中有 `ida.exe` 才调用 IDA 安装助手，取得配置后才纳入服务。`-SkipIda` 跳过该助手和服务。`-SkipDeps` 会让该助手跳过 pip 安装，仍检查本地已有文件。
   - 脚本在 `agent_dir` 写入 `AGENTS.md`、`seep-system.md`，保留旧 `SYSTEM.md`，在 `extensions/` 安装 `security-audit-interceptor.ts`、`load-system-prompt.ts` 和 `cmd-guard`。
   - 默认将库存脚本复制到 `agent_dir/seep-inventory/tool_inventory.py` 并在已安装的 `AGENTS.md` 写入调用路径。`-SkipInventory` 跳过两项，`tool_inventory` 为 `null`。源脚本缺失时告警，摘要也将此项留空。用户的 `tools.json` 不属于安装文件。
   - `Tool/skill` 复制到 `shared_skills_dir`，排除 `update`，展平 `safe-skills`，发现无收据的同名目录会停止。已受管目录只更新内容未被改动的文件。`-SkipSkills` 跳过复制和清单生成，`shared_skills_manifest` 和 `shared_receipt` 均为 `null`。

3. **核对 MCP 加载路径**。`mcp_services` 仅列出本次生成的服务，`degraded` 只反映 Python 的 `mcp` 导入情况。服务列表为空时，`state/kettu-mcp-add.json` 为 `{}`，`pi_mcp` 为 `null`，跳过 Pi 的 `mcp.json` 写入和 Kettu 登记。跳过的项目可能留有旧文件或旧条目。

   - **Pi 原生配置**。有服务时脚本创建或合并 `agent_dir/mcp.json`，只补缺失项。同名项的启动命令及参数一致时保留其全部字段，包括自定义环境变量、超时和停用状态。备份与待写文件的原始内容必须一致。`pi_mcp` 记录路径。遇到已知别名或相同启动命令和参数时跳过重复项；损坏的 JSON、重复键或归属冲突会阻止写入。普通 Pi 的包列表按包名去重，保留版本、对象、禁用和筛选设置。本地包优先读取清单中的名称。识别多个可能的客户端时保留原记录，实际加载结果需在宿主核对。
   - **Kettu 分配**。安装器生成登记文件。先查已有服务，按需登记并分配给目标 Bot。用 `mcp_add_file` 所指文件的键作服务名、值作 `add_mcp_server` 的配置字符串。避免与 Pi 重复加载，勿盲目全局开关。

4. **同步 Bot 角色，再在接单端验收**。角色源文件为 `setup/kettu-bot/bot-role.md`，由 `setup/kettu-bot/sync-role.ps1` 写入目标 Bot 的 `ROLE.md`（只替换 `<!-- seep:begin -->` 与 `<!-- seep:end -->` 之间，标记外的用户内容保留；首次替换前自动备份 `ROLE.md.bak-<时间>`）。默认 handle 为 `seep-orig`，可加 `-BotHandle`、`-BotsRoot`、`-DryRun`。改完角色要新开 Bot 会话才会读到。

   确认 Bot 与角色匹配，重启智能体后用新会话检查所需技能的 `SKILL.md` 能否读取，逐项记录服务是否已登记、接单会话是否可见、无害自检是否通过。未测项标明未测。

   加载拦截扩展的 Pi 新会话默认关闭实验模式。以 `lab:` 或 `lab：` 开头的消息可在当前会话开启该模式，`退出实验` 可关闭。其他智能体不会继承 Pi 会话状态。自定义 `-AgentDir` 时另核对提示词来源，拦截扩展优先查找 `~/.pi/agent/seep-system.md`。

5. **更新（#19）**。本版通用更新脚本无参数或传 `-Check` / `--check` 时仅查询本地状态，不会拉取或重装。查询成功也不能说明已是上游最新版。`-ReinstallLocal` / `--reinstall-local` 明确选择从当前目录重装；旧参数 `-NoPull` / `--no-pull` 含义相同。查询与重装互斥。`-CheckCapabilities` / `--check-capabilities` 实际查询返回未测（退出 1）。原作者版本由维护者核实来源、固定完整提交后按 `fork/README.md` 比对。轻量安装单独维护，保留原摘要、清单和备份，复核更新后的差异。

6. **收据与旧安装（#03）**。安装摘要中的 `agent_receipt` 和 `shared_receipt` 分别指向对应根下的 `.seep-install-receipt.json`。普通文件收据记录安装器实际写入的路径、类型、文件大小和摘要；目录归属不覆盖用户新增的子项。Pi 中完全相同的旧文件保留但不接管，遇到不同内容、在用的受管文件缺失或被改动时停止。先核对原件与本地修改，再决定如何处理。更新只清理本次组件中已退役且指纹仍相符的文件及空目录。

   旧版 v1 收据不接管已有配置。v2 另按字段保存本次实际新增的服务和包的指纹，不保存配置原文。预览按服务名、包下标列出删除项。卸载只移除唯一匹配的条目，保留用户手改和重复项；`release` 表示仅放弃旧记录。若要保留整个字段及其收据，使用 `-KeepMcp`、`-KeepPackages` 或 Bash 的 `--keep-mcp`、`--keep-packages`。

7. **故障与恢复（#04）**。普通 Pi 文件和配置按批备份；轻量安装同时处理共享文件和状态。所有备份准备好后才替换，遇错尝试逆序还原。依赖安装、外部程序、Bot 和服务登记不在此范围内。进程被强制结束或自动恢复失败时，按同一批次后缀核对各根的 `.seep-recovery.json`，逐根预览，确认后加 `--apply`。缺少备份、日志校验失败或文件后来又被修改时先保留现场。不要把备份目录整体复制回去。

   | 范围 | `--agent` 指向 | `--backup` 指向 |
   |---|---|---|
   | `pi` | `agent_dir` | 该根下 `backup-kettu-bot-<批次>`、`backup-pi-<批次>` 或 `backup-uninstall-<批次>` |
   | `shared` | `shared_skills_dir` | `<StateRoot>/backups/shared-skills/<批次>`，或该共享根下的卸载备份 |
   | `state` | `<StateRoot>/state` | `<StateRoot>/backups/state/<批次>` |

   只为有变化的范围建立备份。使用仓库根下的以下命令预览，将尖括号内的值替换为上表对应路径。

   ```powershell
   python -IB setup/install_receipt.py recover --scope pi --agent "<Pi 根>" --backup "<Pi 批次备份>"
   python -IB setup/install_receipt.py remove --scope shared --agent "<共享根>"
   ```

8. **卸载与快照（#12）**。按安装时的目录设置环境变量后，用 `setup/uninstall.ps1 -DryRun` 或 `setup/uninstall.sh --dry-run` 预览 Pi 卸载。存在收据时仅移除指纹匹配的文件、配置项和已清空的列明目录；无收据时不删除文件、包或配置条目，深度清理也不按名称接管。旧备份仍可用于恢复。共享根单独预览，核对后加 `--apply`。用 `python -IB setup/pi-agent-snapshot.py snapshot before.json --shared-root "<共享根>"` 采集两根，操作后用相同参数生成 `after.json`，再运行 `python -IB setup/pi-agent-snapshot.py diff before.json after.json`。共享根须有有效收据，只比较列明项。省略 `--shared-root` 时只检查 Pi；快照保存到受管目录以外。

9. **普通安装入口（#06、#09）**。PowerShell 必要步骤失败会传递非零退出码；可选步骤失败单独提示。Bash 的 Pi 预检和写入共用 `SEEP_MCP_TEMPLATE` 指定的文件，未设置时读取 `Tool/mcp/mcp.json.template`。该模板随仓库提交并登记为 `KETTU-MCP-TEMPLATE`，含 `seep`、`js-reverse`、`playwright` 三个受管条目及 `<SEEP_ROOT>`、`<SEEP_PYTHON>` 占位符；`ida` 仍由 `SEEP_IDA_ROOT` 或 `--ida-root` 触发。缺失、内容无效或无受支持条目时，在解压和安装 Python 依赖前停止；`--skip-pi` 跳过此项预检及写入。
