# SEEP Reverse Lab — Kettu Bot（上游最小路线）

这个仓库是原作者项目 [angusdevgo/Seep-Reverse-Lab](https://github.com/angusdevgo/Seep-Reverse-Lab) 的公开 fork。
**相对上游只新增本目录与仓库根的 `INSTALL-KETTU.md`，不改上游任何一条文件**；原作者更新后用
`git fetch upstream && git merge upstream/main` 合并即可（预期无冲突）。

## 和原版安装的唯一区别

- **Pi Agent**：安装上游的 `Tool/prompts/SYSTEM.md` → `~/.pi/agent/seep-system.md`、`AGENTS.md`、`Tool/prompts/extensions/*.ts`；另外安装 Pi 命令守卫 cmd-guard（防卡死，SEEP 放宽预算）。**不修改** Pi 的 `mcp.json` / `settings.json`，也不把技能复制到 `~/.pi/agent/skills`。
- **Kettu**：把上游 `Tool/skill`（含 `safe-skills` 展平）复制到 Kettu 共享技能目录 `%USERPROFILE%\.agents\skills`；生成 Kettu 官方 `add_mcp_server` 用的配置（`seep`、`seep-ida`、`seep-js-reverse`、`seep-playwright`），由 Kettu 会话里的 AI 用官方工具登记。
- **`lab:` 手动启用**：和上游原版一致——在 Pi 或 Kettu Bot 聊天里以 `lab:` / `lab：`（或 `实验：` 等）开头启用 SEEP；普通对话不会加载 SEEP 纪律。
- 安装时会在**已安装的副本** `~/.pi/agent/AGENTS.md` 末尾追加“命令超时约定”，在 `seep-system.md` 末尾追加本机仓库/技能路径说明；上游仓库源文件保持不变。

## 新电脑安装步骤（照着做）

1. **克隆仓库**（公开仓库，任意目录都可以，下面以 `D:\Project\seep-reverse-lab-kettu` 为例）：

   ```powershell
   git clone https://github.com/gthubtom1/seep-reverse-lab-kettu.git D:\Project\seep-reverse-lab-kettu
   ```

   或 `gh repo clone gthubtom1/seep-reverse-lab-kettu D:\Project\seep-reverse-lab-kettu`。

2. **运行安装脚本**（在仓库根或任意目录都行，脚本会自己定位仓库）：

   ```powershell
   powershell -ExecutionPolicy Bypass -File D:\Project\seep-reverse-lab-kettu\setup\kettu-bot\install-kettu-bot.ps1
   ```

   可选参数：
   - `-IdaRoot "D:\Tools\disasm\IDA Pro 9.3"`：指定 IDA 安装目录；不传则看环境变量 `SEEP_IDA_ROOT`；都没有就跳过 `seep-ida`。
   - `-Python <python.exe>`：指定能 `import mcp` 的 Python 3.11+；默认自动探测。
   - `-AgentDir` / `-SharedSkillsDir` / `-StateRoot`：自定义目录（一般不用传）。
   - `-SkipDeps` / `-SkipSkills` / `-SkipIda`：跳过对应步骤（排障用）。

   脚本会做这些事：
   - 探测 Python；缺少 `mcp` 时调用上游 `setup/install-python.ps1` 安装依赖；
   - 解压离线依赖 `node_modules.zip` / `venv.zip`（按正确的父目录解压，避免上游旧脚本的嵌套目录问题），必要时构建 js-reverse-mcp（`npm run build`）；
   - 备份并安装 Pi 提示词 + 扩展 + `cmd-guard` 到 `~/.pi/agent`；
   - 备份并复制上游技能到 `%USERPROFILE%\.agents\skills`；
   - 生成 `%LOCALAPPDATA%\Seep\KettuBot\upstream-route\state\kettu-mcp-add.json` 和 `kettu-next-steps.md`。

3. **在 Kettu 里登记 MCP 服务**（由 Kettu 会话里的 AI 使用 Kettu 官方工具完成）：

   - 先调用 `mcp__kettu__list_mcp_servers` 看现有服务；
   - 读取上面生成的 `kettu-mcp-add.json`，里面每个键是服务名，值是可传给 `add_mcp_server` 的 config 字符串；
   - 逐项调用 Kettu 官方工具：

     ```text
     mcp__kettu__add_mcp_server({ name: "<服务名>", config: "<对应 config 字符串>" })
     ```

   - 再次 `list_mcp_servers` / `check_mcp_server`，确认状态为 connected（工具数以实际为准）。
   - 服务名固定为：`seep`、`seep-ida`、`seep-js-reverse`、`seep-playwright`（某个服务未就绪时文件里会少一个键，跳过即可）。配置只含 command/args，不含任何密钥；不要写进 Pi 的 `mcp.json`。

4. **Bot 入口**：本安装脚本只完成 Pi/Kettu 文件部署；按 Kettu 官方方式（`create_bot` 或 UI）创建一个 Pi agent 的 Bot，名称建议 `SEEP 逆向专家（原版）`、handle 建议 `seep-orig`，`roleMarkdown` 使用本仓库 `setup/kettu-bot/bot-role.md` 的全文。创建后在新 Bot 会话验收：
   - 发一条以 `lab:` 开头的任务，确认 SEEP 纪律被注入并开始按流程工作；
   - 发一条不带 `lab:` 的普通消息，确认不会自动进入 SEEP；
   - 能看到/搜索到 `softseep` 等共享技能与 SEEP MCP 工具。

5. **以后跟随原作者更新**：

   ```powershell
   cd D:\Project\seep-reverse-lab-kettu
   git fetch upstream
   git merge upstream/main
   powershell -ExecutionPolicy Bypass -File setup\kettu-bot\install-kettu-bot.ps1
   ```

   重跑安装脚本会刷新 Pi 提示词/扩展/共享技能并重新生成 MCP 配置；如果仓库路径没变，Kettu 里的 MCP 配置一般不用重新登记；变了就按新 `kettu-mcp-add.json` 更新对应服务。

6. **卸载本路线**：先在 Kettu 移除新建的 Bot 与 `seep`、`seep-ida`、`seep-js-reverse`、`seep-playwright` MCP 服务；再删除本次安装的 Pi 文件（原文件已在 `~/.pi/agent/backup-kettu-bot-*` 备份）；按 `state\shared-skills-manifest.json` 的 `managed_directories` 删除共享技能目录；删除 `%LOCALAPPDATA%\Seep\KettuBot\upstream-route`。旧私有仓库 `D:\Project\SSSSSSSSSSSSEP` 与旧部署的清理另行处理。
