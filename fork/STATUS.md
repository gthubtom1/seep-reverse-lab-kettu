# SEEP 轻量 fork · 当前状态（唯一入口）

> 新会话先读这一份。**日期 2026-12-27。** 其余文档分两类：`fork/` 与 `INSTALL-KETTU.md` 是本 fork 的现状；`README.md`、`MANUAL/`、`docs/`、`Tool/` 是原作者的内容，描述的是上游路线，不能当作本 fork 的部署说明。

## 〇、三仓模型（2026-12-27 起）

| 仓 | 路径 | 作用 |
| --- | --- | --- |
| GitHub | `github.com/gthubtom1/seep-reverse-lab-kettu` | 权威副本，别人/新电脑都从这里拉 |
| 开发仓 | `D:\Project\seep-reverse-lab-kettu` | 改代码、跑验收、提交、推送；不装、不跑服务 |
| 部署仓 | `D:\Seep-Deploy` | **只装不改**；Pi 的 `mcp.json` 与 Kettu 的 4 组服务都指向这里 |

更新流程（只走一条）：

1. 开发仓改完 → `git push origin main`；
2. 部署仓 `git pull`（拉同一份代码，不在部署仓改任何文件）；
3. 在部署仓重跑 `setup/kettu-bot/install-kettu-bot.ps1`（有 IDA 带 `-IdaRoot`）；
4. 重启 Kettu 与 Pi 会话（MCP 是会话启动时握手）。

为什么不共用目录：开发仓有未提交改动、有临时分支时，运行中的服务会读到“半成品”；两边分开以后，改动上线必须经过 push → pull 这一步。

## 一、一句话现状

代码已完成并定版（`main` = `1232066`，标签 `v1.0.0`~`v3.0.0-1.15.0-20261226`），**本机已部署到部署仓 `D:\Seep-Deploy`**（6 个 SEEP 相关 MCP：seep 4 组 + ghidra + x64dbg），开发仓仅供维护。

| 项 | 值 |
| --- | --- |
| 交付提交 | `6e9f1707cac7`（V11 合并提交） |
| 当前 main | `1232066`（三仓一致：开发仓 / 部署仓 / GitHub） |
| 分叉起点 B | `441e0f352266cd25be74bfb33ee6cc1b399372f9` |
| 上游目标 U / 已验收基线 | 均无，`last_accepted_upstream` 保持 `null` |
| 离线验收 | `python -IB fork/accept.py` → **退出 0，16 组 384 项** |
| 台账 | `python -IB fork/check.py --local HEAD --json` → 退出 10（仅本地清点），0 漏登 |
| 外部工具仓 | `SEEP_TOOLS_DIR = D:\Tools`（注册表 40 项；仅 burp 付费未装） |
| MCP 套件 | `ghidra`（20 工具）与 `x64dbg`（80 工具）已连通；安装器已按 `setup/mcp-kit.json` 探测并入（Pi 与 Kettu 配置文件同源）；x64dbg 插件随仓库分发并自动部署；IDA 走 idalib 无界面（无需开 IDA）；Kettu 库注册需一次 `add_mcp_server`（安装器无 API） |
| 定制档案技能 | `custom-fork-dossier` 随安装分发；档案固定放 `<目标>/_seep_analysis/dossier` |
| 本机部署 | Pi `~/.pi/agent`（AGENTS/seep-system/extensions/库存齐，收据 19 条）；共享技能 20 个；Kettu 库 6 条服务 + agent-desktop |

## 二、要重装：两条路线，按需要选

| 路线 | 命令 | 装到哪里 |
| --- | --- | --- |
| **Kettu Bot 路线**（Pi 完整部署 + 技能共享 + Bot 入口，推荐） | `powershell -NoProfile -ExecutionPolicy Bypass -File ./setup/kettu-bot/install-kettu-bot.ps1`（有 IDA 加 `-IdaRoot "<IDA 目录>"`，没有加 `-SkipIda`） | Pi `~/.pi/agent`、共享技能 `~/.agents/skills`、状态 `%LOCALAPPDATA%\Seep\KettuBot\upstream-route` |
| 普通 Pi 路线（上游风格，技能装进 Pi 私有目录） | `powershell -NoProfile -ExecutionPolicy Bypass -File ./setup/install.ps1` | Pi `~/.pi/agent`（含 `skills/`） |

装完再跑两步：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./setup/generate-configs.ps1   # 生成 setup/cordis.generated.yml，否则 verify 报 ❌
powershell -NoProfile -ExecutionPolicy Bypass -File ./setup/kettu-bot/sync-role.ps1  # 把 bot-role.md 写进 Kettu 的 Bot；没有 bot 时用 -PrintRole 手贴
```

**从旧部署升级的注意**：安装器不接管“已有但无收据”的同名文件（内容相同则跳过、不同则硬停）。收据为空时卸载是空操作，且仓库下次变化会判成 `unmanaged file conflict`。处理办法见 `INSTALL-KETTU.md` 的“从旧部署升级”一节。

## 三、验收标准（唯一指标）

```bash
python -IB fork/accept.py        # 退出 0 = 通过；退出 2 = 有源码缺项或需运行时证据
python -IB fork/check.py --local HEAD --json   # 退出 10 = 仅本地清点，正常
powershell -NoProfile -ExecutionPolicy Bypass -File ./setup/verify.ps1   # 工作台体检，READY/❌
```

真机六项（V11 交接词的 C1–C6）见 `fork/history/V11-DELIVERY.md`。

## 四、需求边界（防止再次扩张）

用户真实需求只有这些：fork 原作者（最小改动、零冲突）→ 只加部署流程与一个 Bot → Pi 完整部署、MCP 与技能共享给 Kettu → Bot 角色极简（判权归属/判定点/三段式派活/措辞变换/模型路由/被拒攀登）→ 融合旧版二开的通用工程能力（工具发现、配置保护、收据回滚、卸载不误删）→ 上游跟随时靠台账快速适配。

**明确不做**：新增领域/知识库、发布打包、依赖时效观察、技能迁移重写器、子模块锁定、多轮“继续优化”。
**唯一仍算越界的东西**：`.github/workflows/upstream-sync.yml` + `setup/sync-upstream.*`（第三方镜像同步），用户从未要求，可整体退休。

## 五、文档地图

| 文档 | 性质 | 什么时候读 |
| --- | --- | --- |
| `INSTALL-KETTU.md` = `setup/kettu-bot/README.md`（字节一致） | **现状**：五步换机、参数、验收、旧部署升级、恢复 | 安装/换机/排查 |
| `fork/README.md` | **现状**：台账与合并前比对的做法 | 跟随上游 |
| `fork/changes.json` | **现状**：58 个编号、90 条路径（截至本文），每个改动的目的/归属/退役条件 | 想知道“我们改了什么” |
| `fork/history/V11-DELIVERY.md` | **现状**：C1–C6 实测证据、未测项、回退方式 | 验收/回退 |
| `fork/history/V10-local.md` | **历史**：V10 候选的“不予签收”结论（当时缺 #09） | 只作历史；#09 已在 V11 修好 |
| `fork/history/HANDOFF.template.md` | 模板 | 写新交接时用 |
| `README.md` / `README.zh.md` / `INSTALL.md` / `CHANGELOG.md` / `DSH-PROFILE.md` / `MANUAL/` / `docs/` / `Tool/` | **上游**：原作者的设计与路线（含 DSH、relay、打包等本 fork 不负责的部分）。`CHANGELOG.md` 记的是上游版本，不记本 fork 的改动 | 只作上游资料；本 fork 的改动看 `fork/changes.json` |

## 六、已知未测（不要当成已支持）

1. 原生 Linux / macOS 安装（Git Bash 只代表 Windows）；`setup/verify.sh` 未在本机跑过。
2. 跨智能体会话的工具/技能可见性（Kettu 库已把 4 组服务分配给 Claude Code / Codex / OpenCode / Antigravity，但“派生会话里真的能调用”未逐个实测）。
3. `.github/workflows/upstream-sync.yml` 未在线上跑过。
4. 原作者目标提交未指定，未做真实上游合并与三方比对。

## 七、本机清理记录（2026-12-27）

卸载与清理的内容、保留的归档与备份路径，见本文档末尾的“清理记录”一节；归档在 `D:\Project\_seep-old-archive-20261226`（二开文档、v1 配置、旧 bot 日志、装前快照），全量 Git 备份为 `D:\Project\_backup_seep_v11.bundle`。

## 清理记录

- 卸载：`setup/uninstall.ps1 -Yes` 按收据移除 19 项（`AGENTS.md`、`seep-system.md`、`extensions/*`、`seep-inventory/*`）。
- Pi `mcp.json` 移除 4 个 seep 服务（保留 `magpie`）；`~/.pi/agent` 的收据、库存、安装备份一并删除。
- 共享技能目录移除 10 个 SEEP 技能与收据（保留用户自己的 9 个）。
- Codex：还原 `~/.codex/config.toml`（移除 4 组 seep），清空 `~/.codex/skills` 的 10 个 SEEP 技能。
- Kettu：删除 4 条旧 `seep-kettu*` MCP；4 条新服务的条目已从 `settings.json` 移除（运行中的界面需重启后消失）；`@seep` bot 已删除。
- 删除旧部署与旧克隆：`D:\Seep-Deploy`（877M）、`D:\Seep-Reverse-Lab`（871M）、`%LOCALAPPDATA%\Seep`、`~/.seep`、`D:\Project\seep`、旧 Pi 备份 5 个、`/d/tmp` 测试根 20 余个。
- 本仓库删除工作区生成物（置 `node_modules`、`.venv`、`build`、`__pycache__`，共约 336M），安装时会从归档重建。
