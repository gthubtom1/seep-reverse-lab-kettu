# V10 本地候选交接记录 · 2026-12-26

> **历史记录（2026-12-26）**：本文的“不予签收”结论只描述当时状态，其中唯一缺口 #09（Bash 默认模板）已在 V11 修复并验收。当前状态见 [../STATUS.md](../STATUS.md) 与 [V11-DELIVERY.md](V11-DELIVERY.md)。

**结论：通用工程改动已通过所列离线回归，全项目不予正式签收。** 源码检查明确发现 #09 缺项；部署和宿主未测。责任人：fork 维护者；复核：集成会话独立重跑。依据为 V10 必选 01–24，按需 25–28 未触发。

| 对象 | 依据 |
| --- | --- |
| B 分叉起点 | `441e0f352266cd25be74bfb33ee6cc1b399372f9` |
| F 本次改动前 / 上一份本地离线候选 | `ae05ad673d440449f066b392d18e237f3148096a`；不代表曾通过全项目验收 |
| C 完整离线回归 | `be8067efd9388c189f0d32158a34a532a54b1c4f`，分支 `integration/v10-verified-local`；之后仅登记与说明 |
| 本地交接 | `delivery/seep-v10-local`，按首个父提交回到 F；通过 Git 历史定位合并提交 |
| U / R / 上次通过的上游 | 均无。未指定原作者目标，未做原作者合并，`last_accepted_upstream` 保持 null |

## 变更与证据

- #03：6af2595 保留无收据的同名文件、包和配置，深度清理不例外；有收据仍核对指纹。
- #16、18：0a4917e 拒绝无效包清单，按可用锁文件核对版本；摘要区分生成、合并或保留、未核实、未测和跳过。没有锁文件时不推断版本匹配，真实归档和宿主未验。
- #19：ddd525c 将查询和重装分开。无参数只查本地，显式重装沿用当前目录，旧参数 NoPull 仍表示重装。未拉取任何版本。
- #22、23：3277ed0、7b79c00、016f582、3b87e42 限定暂存和手动入口范围，二次核对路径，要求来源和文件证据。未知或冲突不推进，旧记录只有提交号不能证明文件一致；保留改动和退役文件供人工复核。未运行线上工作流。
- #13、20、24：be8067e 增加独立源码检查和按影响选组的离线报告；本记录与台账保留复核依据。

### 复跑

在 C 的干净工作树运行 `python -IB fork/accept.py`，Windows、Python 3.12.0，脚本覆盖 Windows PowerShell 5.1、PowerShell 7 及 Git Bash。16 组共 384 项通过，失败、跳过和超时均为 0，检查前后提交和工作树状态一致。整体退出 **2**：`default_bash_template_unavailable`。测试使用临时根、模拟配置、合成归档和命令替身。

| 离线组 | 通过数 | 离线组 | 通过数 |
| --- | ---: | --- | ---: |
| fork | 11 | install_agent_dir | 18 |
| config_parity | 23 | install_exit | 22 |
| install_receipt | 21 | kettu_python_preflight | 46 |
| uninstall_agent_dir | 60 | dependency_integrity | 26 |
| pi_agent_snapshot | 23 | update_dryrun_exit | 28 |
| mcp_merge | 28 | verify_agent_dir | 18 |
| pi_config_preservation | 22 | sync_upstream | 11 |
| optional_config | 4 | upstream_scope | 23 |

#01、02、04、05、06、12、21 沿用原验收范围并复查相应离线组。#08 沿用 3b37152 的历史结果，未计入本次。集成期间 Bash 测试夹具缺少模拟目录，补齐后复测；手动入口测试将 Windows 的 python3 商店别名隔离到临时解释器入口，复验两份脚本均向外传回模拟失败码 17。

### 未签收依据

- #09：干净检出没有受跟踪的 Bash 默认模板。外部测试输入不满足默认安装要求。
- #07、10、11、13–15、17：运行时来源、宿主装载与重复实例、部署副本、协议状态、实际使用路径和两种布局缺少完整的本版证据。宿主版本、登记和可调用性均未核实。此处没有用历史部署或模拟结果替代实测。
- #20：本机未取得原生 Linux 结果；Git Bash 只算 Windows。离线选择器对需运行时证据的改动另报复核，未覆盖专项运行时验收。#16、18、19、22、23 的结果限于上述本地范围。

## 归属与回退

F 到本地交接共 26 条路径，涉及 `KETTU-DOCS`、`KETTU-INSTALL`、`FORK-README`、`FORK-LEDGER`、`UPDATE-DRYRUN-EXIT`、`UPDATE-DRYRUN-TESTS`、`KETTU-PYTHON-PREFLIGHT-TESTS`、`UNINSTALL-AGENT-DIR`、`UNINSTALL-AGENT-DIR-TESTS`、`OFFLINE-INTEGRITY`、`OFFLINE-INTEGRITY-TESTS`、`MIRROR-CI-SCOPE`、`MIRROR-SCOPE-TESTS`、`MIRROR-SOURCE-RECEIPT`、`MIRROR-MANUAL-SCOPE`、`FORK-OFFLINE-ACCEPT`、`FORK-V10-HANDOFF`。相对 B 合计 41 增、27 改、43 个 ID。用 `python -IB fork/check.py --local HEAD --json` 复核，预期仅本地清点（10），未登记、缺项和待复核均为空。没有 U、R，同名、上游依赖变化、合并丢失和退役候选不作判断。无实际退役或上游基线变更。

发现误删、越界写入或本地回归时，在干净分支确认交接合并提交的第一父提交为 F，再执行 `git revert -m 1 <交接合并提交>`，复核树及回归。后续已有改动时先核对冲突，不重置他人提交。未推送、未同步真实镜像、未部署、未替换个人设置，无本次数据需要恢复。代码回退不等同于配置恢复。
