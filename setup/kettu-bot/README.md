# SEEP Reverse Lab — Kettu Bot（轻量版）

## 先确认 Bot 和安装路线

核对目标 Bot 身份和智能体，再到安装时选定的 `-StateRoot` 下查 `<StateRoot>/state/install-summary.json`，`route` 应为 `kettu-bot-upstream-minimal`。默认根为 `%LOCALAPPDATA%\Seep\KettuBot\upstream-route`，缺少该环境变量时用 `%USERPROFILE%\.seep-kettu-upstream-route`。

按 `installed_at` 和 `state_root` 核实批次，用 `repo_root`、`agent_dir`、`shared_skills_dir` 定位仓库、Pi 和共享技能，用 `python`、`node` 核对运行环境。`mcp_add_file`、`shared_skills_manifest` 分别指向登记配置和技能清单（如有）。

从 `5f66077` 起，摘要包含 `tool_inventory` 和 `pi_mcp`，当时即使服务为空也记录 Pi 路径。#05（`84f9ca4`）新增 `degraded` 和 `mcp_services`，缺字段时查对应文件和安装记录。

`v1/seep-workbench/current/bot/entry.json`、`resources.json` 和 `seep-kettu*` 属于旧私有部署，轻量版无需补装。若角色仍指向旧入口、摘要缺失或配置不符，保留现场，将版本、路线和脱敏后的差异反馈给维护者。不要复制旧备份或创建空文件来满足旧路径。

## 新电脑安装与交接（#05）

1. **准备安装**。`-AgentDir` 和 `-SharedSkillsDir` 分别默认指向 `%USERPROFILE%\.pi\agent` 和 `%USERPROFILE%\.agents\skills`。脚本先检查现有的 Pi 配置。遇到损坏的 JSON、重复键、结构异常或同名服务的启动命令和参数有冲突时会停止。请核对报错文件与备份后再重试。确认版本和参数后，在仓库根运行以下命令。

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup\kettu-bot\install-kettu-bot.ps1
   ```

2. **核对参数与安装结果**

   - `-Python` 指定解释器，省略时自动探测。写入前检查 Python 3.11+ 和隔离启动，指定的解释器未通过检查即停止。缺 `mcp` 时默认调用 `setup/install-python.ps1`，补装或复检失败即停止。`-SkipDeps` 跳过补装、离线包解压和 JS 构建，仍做预检和导入检查。此时若导入失败，`degraded=true`，跳过 `seep` 服务，其他服务独立判断。
   - Node 服务需找到 Node 和对应入口，Playwright 还需 `node_modules`。`-IdaRoot` 优先于 `SEEP_IDA_ROOT`，目录中有 `ida.exe` 才调用 IDA 安装助手，取得配置后才纳入服务。`-SkipIda` 跳过该助手和服务。`-SkipDeps` 会让该助手跳过 pip 安装，仍检查本地已有文件。
   - 脚本在 `agent_dir` 写入 `AGENTS.md`、`seep-system.md`，移除旧 `SYSTEM.md`，在 `extensions/` 安装 `security-audit-interceptor.ts`、`load-system-prompt.ts` 和 `cmd-guard`。
   - 默认将库存脚本复制到 `agent_dir/seep-inventory/tool_inventory.py` 并在已安装的 `AGENTS.md` 写入调用路径。`-SkipInventory` 跳过两项，`tool_inventory` 为 `null`。源脚本缺失时仅告警，摘要仍可能列出路径，需核实文件。
   - `Tool/skill` 复制到 `shared_skills_dir`，排除 `update`，展平 `safe-skills`，先移走同名目录做备份。`-SkipSkills` 跳过复制和清单生成，`shared_skills_manifest` 为 `null`。

3. **核对 MCP 加载路径**。`mcp_services` 仅列出本次生成的服务，`degraded` 只反映 Python 的 `mcp` 导入情况。服务列表为空时，`state/kettu-mcp-add.json` 为 `{}`，`pi_mcp` 为 `null`，跳过 Pi 的 `mcp.json` 写入和 Kettu 登记。跳过的项目可能留有旧文件或旧条目。

   - **Pi 原生配置**。有服务时脚本创建或合并 `agent_dir/mcp.json`，只补缺失项。同名项的启动命令及参数一致时保留其全部字段，包括自定义环境变量、超时和停用状态。备份与待写文件的原始内容必须一致。`pi_mcp` 记录路径。
   - **Kettu 分配**。安装器生成登记文件。先查已有服务，按需登记并分配给目标 Bot。用 `mcp_add_file` 所指文件的键作服务名、值作 `add_mcp_server` 的配置字符串。避免与 Pi 重复加载，勿盲目全局开关。

4. **在接单端验收**。确认 Bot 与角色匹配，重启智能体后用新会话检查所需技能的 `SKILL.md` 能否读取，逐项记录服务是否已登记、接单会话是否可见、无害自检是否通过。未测项标明未测。

   加载拦截扩展的 Pi 新会话默认关闭实验模式。以 `lab:` 或 `lab：` 开头的消息可在当前会话开启该模式，`退出实验` 可关闭。其他智能体不会继承 Pi 会话状态。自定义 `-AgentDir` 时另核对提示词来源，拦截扩展优先查找 `~/.pi/agent/seep-system.md`。

5. **更新**。先核对工作树、目标提交、远端和分支跟踪关系，勿假定已配置 `upstream` 或跟踪分支。按维护者确认的版本同步，保留原摘要、清单和备份，核对参数后再重跑轻量安装脚本。对比新旧配置，复核两条加载路径和接单端结果。

6. **恢复与卸载**。已有 Pi 项的备份见 `agent_dir/backup-kettu-bot-*`，共享技能如有备份，按 `state/shared-skills-manifest.json` 的 `backup_directory` 查找。#05 暂无可安全回滚的安装收据。先保存现状，逐项比对备份、归属和后续改动，无法确认时交维护者处理。勿凭 `managed_directories` 直接删除共享目录。勿整份覆盖用户配置或批量移除 Bot 和服务。
