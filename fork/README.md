# Fork 维护

> 当前状态（含部署与否、重装命令、文档地图）见 [fork/STATUS.md](STATUS.md)。本文只讲台账与合并前比对。

B 固定为 `441e0f352266cd25be74bfb33ee6cc1b399372f9`，仅表示分叉起点。当前尚无验收通过的上游基线，`last_accepted_upstream` 为 null。六组原有差异按首次新增提交依次为 2d9e044（14 个）、1a78032（1 个）、5f66077（2 个）。A1 另登记五个文件。

## 在仓库根目录运行（PowerShell）

使用 Python 3 和本地完整 Git 历史。先自测并固定 F，保存打印出的完整哈希供合并后复用。

~~~powershell
python -B -m unittest discover -s fork/tests -v
$F = git rev-parse --verify HEAD
$F
python -B fork/check.py --local $F
$LASTEXITCODE
~~~

V10 本地候选（2026-12-26 时点）对照 B 为 41 个新增、27 个修改，合计 68 个路径、43 个 ID；当前计数见 [STATUS.md](STATUS.md)。干净提交仅做本地清点时预期退出 10。合并前手工指定本地已有的原作者提交 U，核实来源，保存 U 和报告。示例用 JSON 输出，去掉 `--json` 即为文本。

~~~powershell
$U = Read-Host '输入已核实的原作者完整提交哈希'
python -B fork/check.py --local $F --upstream $U --json
$LASTEXITCODE
~~~

另行完成集成并提交后，在同一窗口核对 R。若已换窗口，先用交接记录中的原值恢复 $F 和 $U。

~~~powershell
$R = git rev-parse --verify HEAD
python -B fork/check.py --local $F --upstream $U --result $R
$LASTEXITCODE
~~~

## 本地候选验收

本次证据见 [V10 本地交接记录](history/V10-local.md)。通用更新入口默认只读，`-Check` / `--check` 不拉取也不重装；只有显式 `-ReinstallLocal` / `--reinstall-local`（兼容 `-NoPull` / `--no-pull`）才按当前目录重装。旧说明中的无参数自动更新流程不适用于本候选版。原作者比对、第三方镜像和本地重装分开处理。

在干净提交根目录运行：

~~~powershell
python -IB fork/accept.py --source-only
python -IB fork/accept.py --plan --since $F
python -IB fork/accept.py --since $F
python -IB fork/accept.py
~~~

`--source-only` 检查受跟踪的必需路径、Python 语法和说明一致性，不依赖已安装副本。`--plan` 只列将运行的组。`--since` 需要本地祖先完整哈希，按提交差异选择基础检查和相关测试；未知改动扩大范围。无参数运行全部列入的离线组。输出为 JSON，按环境分别保存到工作树外。Git Bash 结果不能替代原生 Linux。

`accept.py` 退出 1 表示测试失败、超时、跳过或检查期间状态变化；2 表示源码缺项、初始工作树不干净、需要人工复核或参数错误；0 仅表示所选本地检查通过。`host`、`deployment` 单独记录，当前均为 `not_tested`。缺少默认模板时，即使离线组全部通过，仍返回 2。

## 读 fork/check.py 报告

| 退出码 | 含义 |
| --- | --- |
| 0 compared | 已完成指定阶段比对，未发现需复核项。功能验收另记。 |
| 2 | 输入、台账、历史关系或 Git 错误。B 必须同时为 F 和 U 的祖先，R 必须包含 F 和 U。 |
| 10 inventory_only | 仅本地清单通过，缺 U，无法判断同步状态。 |
| 20 review | 按 review 字段逐项复核，包括脏工作区或检查期间状态变化。 |

检查器只读取 F 中的台账和提交树，另查当前 HEAD 与 Git 状态（忽略项除外）。无默认远端，不联网、不写报告、不合并、不部署、不更新基线。

- 对照 B..F 与 B..U，改名按两端计。unregistered 表示未登记路径，same_name 表示同路径变更。上游命中依赖时看 dependency_impacts 中的 ID、路径和触发条件。其余上游路径归 unknown，需人工判断。例如只改 setup/install-python.ps1 也会触发安装和说明复核。
- 合并后继续保留合并前的复核项。remaining 列出 U..R，unexpected_loss 标出 R 与 F 的本地差异项内容、类型或模式不一致，含主动调整。F、U、R 在该路径完全相同时列为 retirement_candidates，确认功能等价后再退役。
- 依 [交接模板](history/HANDOFF.template.md) 记录结果。配置保护、卸载恢复和依赖失败只在临时副本中验证；宿主加载与真实安装结果须另记。

## 维护台账

沿用稳定 ID，补全目的、负责人、精确路径、上游依赖和触发条件、验收步骤及移除条件。file 精确匹配，tree 按目录边界匹配。无直接依赖写空数组。新增用 first-add，修改或删除 B 中已有路径用 first-change。按路径查 B..F 引入历史，已知哈希可用 expected_commit 锁定。同批自登记从首个新增提交解析，避免循环引用。提交后重新清点。

持续以 B 比较会包含历次已集成的上游变化，交接时需对照上次通过版复核。
