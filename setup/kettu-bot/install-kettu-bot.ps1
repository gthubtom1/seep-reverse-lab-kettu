#Requires -Version 5.1
<#
  Seep Reverse Lab — Kettu Bot（上游最小路线）安装脚本

  只新增安装流程；部署内容：
    1. Pi Agent 层：上游 prompts（seep-system.md / AGENTS.md）+ extensions + cmd-guard；
       校验并增量合并 Pi 的 mcp.json，保留用户的同名配置和自定义字段。
    2. Kettu 层：上游 Tool/skill -> ~/.agents/skills（Kettu 共享技能）；
       生成 Kettu 官方 add_mcp_server 配置 state/kettu-mcp-add.json。
    3. 防卡死：安装 cmd-guard（SEEP 放宽预算），并把命令超时约定追加到已安装 AGENTS.md。

  上游文件全部只读；以后同步原作者只需 git fetch upstream + git merge upstream/main。
#>
[CmdletBinding()]
param(
    [ValidateNotNullOrEmpty()][string]$AgentDir,
    [string]$SharedSkillsDir = (Join-Path $env:USERPROFILE '.agents\skills'),
    [string]$StateRoot = '',
    [ValidateNotNullOrEmpty()][string]$Python = '',
    [string]$IdaRoot = '',
    [string]$ToolsDir = '',
    [switch]$SkipDeps,
    [switch]$SkipSkills,
    [switch]$SkipIda,
    [switch]$SkipInventory,
    [switch]$AutoInstallTools
)

$ErrorActionPreference = 'Stop'

function Write-Ok([string]$Message) { Write-Host "    [OK] $Message" -ForegroundColor Green }
function Write-Warn([string]$Message) { Write-Host "    [!!] $Message" -ForegroundColor Yellow }
function Write-Info([string]$Message) { Write-Host "    [..] $Message" -ForegroundColor DarkGray }
function Write-Step([string]$Message) { Write-Host "`n>>> $Message" -ForegroundColor Cyan }

$Repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path

# 工具仓：-ToolsDir 优先，其次 SEEP_TOOLS_DIR，最后平台默认。必须在套件探测之前确定，
# 否则 mcp-kit 的 {tools} 会展开成空串。
if (-not [string]::IsNullOrWhiteSpace($ToolsDir)) {
    $env:SEEP_TOOLS_DIR = (Resolve-Path -LiteralPath $ToolsDir -ErrorAction Stop).Path
} elseif (-not $env:SEEP_TOOLS_DIR -or [string]::IsNullOrWhiteSpace($env:SEEP_TOOLS_DIR)) {
    $env:SEEP_TOOLS_DIR = if ($env:OS -eq 'Windows_NT') { 'D:/Tools' } else { (Join-Path $HOME 'tools') }
}
# 只对本次安装生效，不写用户环境：测试/临时目录会把全局变量污染成 tmp 路径，
# 之后所有 MCP（ghidra/x64dbg）都去那里找目标文件，表现为“连不上/超时”。
Write-Info "工具目录（本次安装）: $env:SEEP_TOOLS_DIR"
# 记录到部署仓内的指针文件：MCP 由 Kettu/Pi 启动时没有本次会话的环境变量，
# 读这个文件即可找到工具目录；文件进 .gitignore，不污染仓库也不写用户环境。
$toolsPointer = Join-Path $Repo '.seep-tools-dir'
try {
    [IO.File]::WriteAllText($toolsPointer, $env:SEEP_TOOLS_DIR, (New-Object Text.UTF8Encoding $false))
} catch {
    Write-Warn "工具目录指针写入失败：$($_.Exception.Message)"
}
if (-not $PSBoundParameters.ContainsKey('AgentDir')) {
    $AgentDir = if ($env:SEEP_AGENT_DIR) { $env:SEEP_AGENT_DIR }
                elseif ($env:PI_CODING_AGENT_DIR) { $env:PI_CODING_AGENT_DIR }
                else { Join-Path $env:USERPROFILE '.pi\agent' }
}
if ([string]::IsNullOrWhiteSpace($AgentDir)) { throw 'Pi 目录不能为空' }
$SharedSkillsDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($SharedSkillsDir)
$AgentDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($AgentDir)
$ToolDir = Join-Path $Repo 'Tool'
$PromptDir = Join-Path $ToolDir 'prompts'
if ([string]::IsNullOrWhiteSpace($StateRoot)) {
    if ($env:LOCALAPPDATA) { $StateRoot = Join-Path $env:LOCALAPPDATA 'Seep\KettuBot\upstream-route' }
    else { $StateRoot = Join-Path $env:USERPROFILE '.seep-kettu-upstream-route' }
}
$StateRoot = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($StateRoot)
$StateDir = Join-Path $StateRoot 'state'
# 上一次安装写入 Pi 的默认值：用于允许升级“我们自己的旧条目”，同时仍拒绝改动用户条目。
$env:SEEP_MCP_BASELINE = Join-Path $StateDir 'pi-mcp-baseline.json'

foreach ($required in @(
        (Join-Path $PromptDir 'SYSTEM.md'),
        (Join-Path $PromptDir 'AGENTS.md'),
        (Join-Path $ToolDir 'skill'),
        (Join-Path $ToolDir 'mcp\seep_mcp_server.py'))) {
    if (-not (Test-Path -LiteralPath $required)) {
        throw "这不是完整的 SEEP 仓库：缺少 $required。请确认在 setup/kettu-bot 下运行安装脚本。"
    }
}

function Test-PythonVersion([string]$Candidate) {
    if ([string]::IsNullOrWhiteSpace($Candidate)) { return $false }
    try {
        if (-not (Test-Path -LiteralPath $Candidate -PathType Leaf)) { return $false }
        $exe = (Resolve-Path -LiteralPath $Candidate).Path
        $ver = (& $exe --version 2>&1 | Out-String).Trim()
        if ($LASTEXITCODE -ne 0) { return $false }
        if ($ver -notmatch '^Python (\d+\.\d+)(?:\.\d+(?:(?:a|b|rc)\d+)?)?$') { return $false }
        if ([version]$Matches[1] -lt [version]'3.11') {
            Write-Info "$exe 版本过低（$ver），需要 Python 3.11+"
            return $false
        }
        # --version 可以在运行时初始化之前退出，单独验证助手使用的隔离模式。
        & $exe -I -B -c 'import sys' *> $null
        return ($LASTEXITCODE -eq 0)
    } catch { return $false }
}

function Test-PythonImportMcp([string]$Candidate) {
    try {
        & $Candidate -c 'import mcp' *> $null
        return ($LASTEXITCODE -eq 0)
    } catch { return $false }
}

function Find-UsablePython {
    $candidates = New-Object System.Collections.Generic.List[string]
    $add = {
        param([string]$Value)
        if ([string]::IsNullOrWhiteSpace($Value)) { return }
        $v = $Value.Trim().Trim('"').Trim("'")
        if (-not $candidates.Contains($v)) { [void]$candidates.Add($v) }
    }
    & $add $env:SEEP_PYTHON
    & $add (Join-Path $AgentDir 'seep-venv\Scripts\python.exe')
    & $add (Join-Path $AgentDir 'seep-venv/bin/python')
    $onPath = Get-Command python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($onPath) { & $add $onPath.Source }
    $pyLauncher = Get-Command py -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($pyLauncher) {
        try {
            $found = & $pyLauncher.Source -3 -c 'import sys;print(sys.executable)' 2>$null
            if ($LASTEXITCODE -eq 0 -and $found) { & $add ([string]($found | Select-Object -Last 1)) }
        } catch { }
    }
    foreach ($p in @(
            'C:\Program Files\Python312\python.exe',
            'C:\Program Files\Python311\python.exe',
            'C:\Program Files\Python310\python.exe',
            'D:\EXE\python\python.exe')) {
        & $add $p
    }
    foreach ($c in $candidates) {
        if (Test-PythonVersion $c) { return $c }
    }
    return $null
}

function Resolve-KettuPython {
    if ($Python) {
        if (-not (Test-PythonVersion $Python)) {
            throw "指定的 Python 不可用：$Python。请装 Python 3.11+ 或换解释器。"
        }
        $base = $Python
    } else {
        $base = Find-UsablePython
        if (-not $base) { throw '未找到可用的 Python 3.11+。请先安装 Python 并加入 PATH，或设置 SEEP_PYTHON，或传入 -Python。' }
    }

    return (Resolve-Path -LiteralPath $base).Path
}

function Initialize-KettuMcpDependency([string]$base) {
    if (Test-PythonImportMcp $base) { return $true }
    if ($SkipDeps) {
        Write-Warn "Python 缺少 mcp 依赖，且已指定 -SkipDeps：seep MCP 配置将跳过。"
        return $false
    }

    Write-Step '安装 Python 协议依赖（调用上游 setup/install-python.ps1）'
    $savedPy = $env:SEEP_PYTHON
    $savedAgent = $env:SEEP_AGENT_DIR
    try {
        $env:SEEP_PYTHON = $base
        $env:SEEP_AGENT_DIR = $AgentDir
        & (Join-Path (Join-Path $Repo 'setup') 'install-python.ps1') | Out-Host
        if ($LASTEXITCODE -ne 0) { throw "上游 install-python.ps1 返回码 $LASTEXITCODE，解释器：$base" }
    } finally {
        $env:SEEP_PYTHON = $savedPy
        $env:SEEP_AGENT_DIR = $savedAgent
    }
    if (Test-PythonImportMcp $base) { return $true }
    throw "Python 仍不能 import mcp：$base。请手动运行 setup\install-python.ps1 后重试。"
}

function Test-DependencyFile([string]$Path) {
    # 先检查父目录，再访问文件；跳过依赖时也只接受非空普通文件。
    $relative = $Path.Substring($Repo.Length + 1)
    $current = $Repo
    foreach ($part in ($relative -split '[\\/]')) {
        $current = Join-Path $current $part
        if (-not (Test-Path -LiteralPath $current)) { return $false }
        Assert-PlainSource $current
    }
    $item = Get-Item -LiteralPath $current -Force
    return (-not $item.PSIsContainer -and $item.Length -gt 0)
}

function Test-PackageMarker([string]$Modules) {
    if (-not (Test-Path -LiteralPath $Modules -PathType Container)) { return $false }
    Assert-PlainSource $Modules
    foreach ($pkg in (Get-ChildItem -LiteralPath $Modules -Directory -Force)) {
        if ($pkg.Name.StartsWith('.')) { continue }
        if ($pkg.Name.StartsWith('@')) {
            Assert-PlainSource $pkg.FullName
            foreach ($child in (Get-ChildItem -LiteralPath $pkg.FullName -Directory -Force)) {
                if (Test-DependencyFile (Join-Path $child.FullName 'package.json')) { return $true }
            }
        } elseif (Test-DependencyFile (Join-Path $pkg.FullName 'package.json')) { return $true }
    }
    return $false
}

function Assert-BuildFreshness([string]$Entry, $LatestInput) {
    if ($LatestInput -and $LatestInput.LastWriteTimeUtc -gt (Get-Item -LiteralPath $Entry).LastWriteTimeUtc) {
        throw "构建入口早于 $($LatestInput.FullName)，请核对并移走旧 build 后重试。"
    }
}

function Ensure-Dependencies {
    & (Join-Path $Repo 'setup\extract-deps.ps1') -Python $script:KettuPython
    if ($LASTEXITCODE -ne 0) { throw "extract-deps.ps1 返回码 $LASTEXITCODE" }

    $jsDir = Join-Path $ToolDir 'mcp\Tool\safe\js-reverse-mcp'
    $build = Join-Path $jsDir 'build'
    $jsIndex = Join-Path $build 'src\index.js'
    $latest = $null
    foreach ($inputName in @('src', 'package.json', 'tsconfig.json')) {
        $source = Join-Path $jsDir $inputName
        if (-not (Test-Path -LiteralPath $source)) { continue }
        Assert-PlainSource $source -Tree
        foreach ($file in (Get-ChildItem -LiteralPath $source -File -Recurse -Force)) {
            if (-not $latest -or $file.LastWriteTimeUtc -gt $latest.LastWriteTimeUtc) { $latest = $file }
        }
    }
    if (Test-DependencyFile $jsIndex) {
        Assert-BuildFreshness $jsIndex $latest
        return
    }

    if (Test-Path -LiteralPath $build) {
        Assert-PlainSource $build
        if (-not (Test-Path -LiteralPath $build -PathType Container) -or
            (Get-ChildItem -LiteralPath $build -Force | Select-Object -First 1)) {
            throw "缺少有效的 build\src\index.js，已保留原文件，请核对并移走 $build 后重试。"
        }
    }
    if (-not (Test-DependencyFile (Join-Path $jsDir 'package.json'))) { throw "缺少 $jsDir\package.json" }
    $npm = Get-Command npm.cmd -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $npm) { $npm = Get-Command npm -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1 }
    if (-not $npm) { throw '缺少 build\src\index.js，且未找到 npm。' }

    Write-Step '构建 js-reverse-mcp（npm run build）'
    try {
        Push-Location -LiteralPath $jsDir
        try {
            & $npm.Source run build 2>&1 | ForEach-Object { Write-Info "$_" }
            if ($LASTEXITCODE -ne 0) { throw "npm run build 返回码 $LASTEXITCODE" }
        } finally { Pop-Location }
        if (-not (Test-DependencyFile $jsIndex)) { throw '构建后缺少有效的 build\src\index.js' }
        Assert-BuildFreshness $jsIndex $latest
    } catch {
        # 仅隔离本次产生的目录，避免失败留下的入口在重试时通过检查。
        if (Test-Path -LiteralPath $build -PathType Container) {
            $failed = Join-Path $jsDir ('.failed-build-' + [guid]::NewGuid().ToString('N'))
            [IO.Directory]::Move($build, $failed)
            Write-Warn "失败构建已保留在 $failed"
        }
        throw
    }
}

function Assert-PlainSource([string]$Path, [switch]$Tree) {
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "安装源不能是链接：$Path"
    }
    if ($Tree -and $item.PSIsContainer) {
        foreach ($child in (Get-ChildItem -LiteralPath $Path -Force)) {
            Assert-PlainSource $child.FullName -Tree
        }
    }
}

function Prepare-PiLayer {
    Assert-PlainSource $ToolDir
    Assert-PlainSource $PromptDir
    Assert-PlainSource (Join-Path $PromptDir 'SYSTEM.md')
    Assert-PlainSource (Join-Path $PromptDir 'AGENTS.md')
    Write-Step '准备 Pi 文件副本'
    New-Item -ItemType Directory -Path (Join-Path $piStage 'extensions') -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $PromptDir 'SYSTEM.md') -Destination (Join-Path $piStage 'seep-system.md') -Force
    Copy-Item -LiteralPath (Join-Path $PromptDir 'AGENTS.md') -Destination (Join-Path $piStage 'AGENTS.md') -Force
    $srcExtDir = Join-Path $PromptDir 'extensions'
    Assert-PlainSource $srcExtDir
    foreach ($f in (Get-ChildItem -LiteralPath $srcExtDir -File -Filter '*.ts')) {
        Assert-PlainSource $f.FullName
        Copy-Item -LiteralPath $f.FullName -Destination (Join-Path $piStage ('extensions\' + $f.Name)) -Force
    }
    Write-Ok 'prompts: seep-system.md / AGENTS.md'
    Write-Ok 'extensions: security-audit-interceptor.ts / load-system-prompt.ts'

    $guardSrc = Join-Path $PSScriptRoot 'pi-extensions\cmd-guard'
    Assert-PlainSource (Join-Path $PSScriptRoot 'pi-extensions')
    Assert-PlainSource $guardSrc -Tree
    $guardDst = Join-Path $piStage 'extensions\cmd-guard'
    New-Item -ItemType Directory -Path $guardDst -Force | Out-Null
    Copy-Item -Path (Join-Path $guardSrc '*') -Destination $guardDst -Recurse -Force
    Write-Ok 'cmd-guard -> extensions\cmd-guard'

    $agentsPath = Join-Path $piStage 'AGENTS.md'
    $agents = [IO.File]::ReadAllText($agentsPath, [Text.Encoding]::UTF8)
    if ($agents -notmatch 'seep-kettu-timeout') {
        $timeoutNote = @'

<!-- seep-kettu-timeout -->
## 本机命令执行约定（命令超时）

普通任务与 SEEP 任务都适用。不写 `timeout` 时命令可能无限等待，把整个会话卡住。

- 可能长跑或耗时不可预估的命令，显式写 `timeout`（秒），不依赖缺省值。
- 全盘或跨目录的 `find` / `grep -r` / `-Recurse`：先限定路径与深度，`timeout` 控制在 120–300 秒。
- 启动 GUI、交互程序或常驻进程：以后台方式启动并立即返回，`timeout` 30–60 秒，不在前台等窗口。
- 命中超时按“范围过大”处理：缩小路径或深度后重试一次，并在记录里写明，不原样重跑。
- cmd-guard 已随本安装流程安装，按命令类型补 60/900/3600/300 秒预算、上限 4 小时；显式预算优先。
'@
        [IO.File]::WriteAllText($agentsPath, ($agents.TrimEnd() + "`n" + $timeoutNote + "`n"), (New-Object Text.UTF8Encoding $false))
    }

    if (-not $SkipInventory) {
        $invSrc = Join-Path $ToolDir 'scripts\tool_inventory.py'
        if (Test-Path -LiteralPath $invSrc) {
            Assert-PlainSource (Join-Path $ToolDir 'scripts')
            Assert-PlainSource $invSrc
            $invDir = Join-Path $piStage 'seep-inventory'
            New-Item -ItemType Directory -Path $invDir -Force | Out-Null
            $invDst = Join-Path $invDir 'tool_inventory.py'
            Copy-Item -LiteralPath $invSrc -Destination $invDst -Force
            $invRoot = $AgentDir
            $invDst = Join-Path $AgentDir 'seep-inventory\tool_inventory.py'
            $binding = ([ordered]@{ python = $script:KettuPython; script = $invDst; data_root = $invRoot } | ConvertTo-Json -Compress)
            $agents2 = [IO.File]::ReadAllText($agentsPath, [Text.Encoding]::UTF8)
            if ($agents2 -notmatch 'seep-kettu-inventory') {
                $invNote = @"

<!-- seep-kettu-inventory -->
### Pi 本机工具清单入口

$binding

用法：``"<python>" -I "<script>" --data-root "<data_root>" list <名称>``；登记用 ``scan <目录>``（可加 ``--verify``），校验单份用 ``verify <路径>``。
工具没有出现在顶层工具列表里时，先用 tool_search 按关键词查找；不要凭一次失败就断定某个能力不存在。

<!-- /seep-kettu-inventory -->
"@
                [IO.File]::WriteAllText($agentsPath, ($agents2.TrimEnd() + "`n" + $invNote + "`n"), (New-Object Text.UTF8Encoding $false))
            }
            Write-Ok '工具发现 -> seep-inventory/tool_inventory.py（list / scan / verify）'
        } else { Write-Warn '未找到 Tool/scripts/tool_inventory.py，跳过工具发现' }
    }

    $systemPath = Join-Path $piStage 'seep-system.md'
    $systemText = [IO.File]::ReadAllText($systemPath, [Text.Encoding]::UTF8)
    if ($systemText -notmatch 'seep-kettu-install') {
        $info = @"

<!-- seep-kettu-install -->
## 本机安装信息（Kettu Bot · 上游最小路线）
- SEEP 仓库根目录：$Repo
- Kettu 共享技能目录：$SharedSkillsDir
- 手册里的 ``Tool/...``、``MANUAL/...`` 相对路径以上面的仓库根目录解析；``references/...`` 相对对应技能文件所在目录解析。
- 本机命令超时由 Pi 扩展 cmd-guard 兜底；较长的命令仍应自己写 timeout（见 AGENTS.md 末尾约定）。
"@
        [IO.File]::WriteAllText($systemPath, ($systemText.TrimEnd() + "`n" + $info + "`n"), (New-Object Text.UTF8Encoding $false))
    }
}

function Get-KettuMcpServices {
    Write-Step '生成 Kettu MCP 配置'
    $services = [ordered]@{}
    $seepServer = Join-Path $ToolDir 'mcp\seep_mcp_server.py'
    if ($script:KettuMcpReady -and (Test-Path -LiteralPath $seepServer)) {
        $services['seep'] = [ordered]@{ command = $script:KettuPython; args = @($seepServer) }
    }

    $nodeCmd = Get-Command node -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    $nodeExe = if ($nodeCmd) { (Resolve-Path -LiteralPath $nodeCmd.Source).Path } else { $null }
    if (-not $nodeExe) { Write-Warn '未找到 Node，js-reverse / playwright MCP 配置跳过' }

    $jsDir = Join-Path $ToolDir 'mcp\Tool\safe\js-reverse-mcp'
    $jsIndex = Join-Path $jsDir 'build\src\index.js'
    if ($nodeExe -and (Test-DependencyFile $jsIndex) -and (Test-PackageMarker (Join-Path $jsDir 'node_modules'))) {
        $services['seep-js-reverse'] = [ordered]@{ command = $nodeExe; args = @($jsIndex, '--isolated') }
    } else {
        Write-Warn 'js-reverse-mcp 未就绪（缺 build\src\index.js、依赖标记或 Node），跳过 seep-js-reverse；可运行 npm run build 后重跑本脚本。'
    }

    $pwDir = Join-Path $ToolDir 'mcp\Tool\safe\playwright-mcp'
    $pwCli = Join-Path $pwDir 'cli.js'
    $pwNm = Join-Path $pwDir 'node_modules'
    if ($nodeExe -and (Test-DependencyFile $pwCli) -and (Test-PackageMarker $pwNm)) {
        $services['seep-playwright'] = [ordered]@{ command = $nodeExe; args = @($pwCli, '--browser', 'chrome', '--headless', '--isolated') }
    } else {
        Write-Warn 'playwright-mcp 未就绪（缺 cli.js/node_modules 或 Node），跳过 seep-playwright'
    }

    if (-not $SkipIda) {
        $idaRoot = if (-not [string]::IsNullOrWhiteSpace($IdaRoot)) { $IdaRoot } else { $env:SEEP_IDA_ROOT }
        if ([string]::IsNullOrWhiteSpace($idaRoot)) {
            # 换机时没人会手填路径：先看 PATH，再扫常见安装位，最后才放弃。
            $probe = @()
            foreach ($exe in @('ida64.exe', 'ida.exe')) {
                $cmd = Get-Command $exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
                if ($cmd) { $probe += (Split-Path -Parent $cmd.Source) }
            }
            $probe += @(
                (Join-Path $env:SEEP_TOOLS_DIR 'disasm'),
                (Join-Path $env:SEEP_TOOLS_DIR 'IDA Pro 9.3'),
                (Join-Path $env:SEEP_TOOLS_DIR 'IDA'),
                'C:\Program Files\IDA Professional 9.3',
                'C:\Program Files\IDA Pro 9.3',
                'C:\Program Files (x86)\IDA Pro 9.3',
                'C:\Program Files\IDA Pro 8.4',
                'C:\Program Files\IDA 9.3'
            )
            foreach ($base in $probe) {
                if ([string]::IsNullOrWhiteSpace($base) -or -not (Test-Path -LiteralPath $base)) { continue }
                if ((Test-Path -LiteralPath (Join-Path $base 'ida.exe')) -or (Test-Path -LiteralPath (Join-Path $base 'ida64.exe'))) {
                    $idaRoot = $base; break
                }
                if (Test-Path -LiteralPath $base -PathType Container) {
                    $sub = Get-ChildItem -LiteralPath $base -Directory -ErrorAction SilentlyContinue |
                           Where-Object { (Test-Path -LiteralPath (Join-Path $_.FullName 'ida.exe')) -or (Test-Path -LiteralPath (Join-Path $_.FullName 'ida64.exe')) } |
                           Select-Object -First 1
                    if ($sub) { $idaRoot = $sub.FullName; break }
                }
            }
            if (-not [string]::IsNullOrWhiteSpace($idaRoot)) { Write-Info "自动探测到 IDA：$idaRoot" }
        }
        if (-not [string]::IsNullOrWhiteSpace($idaRoot) -and
            ((Test-Path -LiteralPath (Join-Path $idaRoot 'ida.exe')) -or (Test-Path -LiteralPath (Join-Path $idaRoot 'ida64.exe'))) ) {
            Write-Info "检测到 IDA：$idaRoot"
            # 仍执行一次官方 IDA 安装脚本（插件 + 旧配置），保持 -SkipDeps 契约与 GUI 用户可用；
            # 但它的 mcp.json 输出重定向到临时目录，Pi 侧只走我们下面的 idalib 条目。
            $idaInstall = Join-Path (Join-Path $Repo 'setup') 'install-ida.ps1'
            if (Test-Path -LiteralPath $idaInstall) {
                $tmpAgent = Join-Path $env:TEMP ("seep-kettu-ida-" + [guid]::NewGuid().ToString('N'))
                New-Item -ItemType Directory -Path $tmpAgent -Force | Out-Null
                $savedAgent = $env:SEEP_AGENT_DIR
                try {
                    $env:SEEP_AGENT_DIR = $tmpAgent
                    [IO.File]::WriteAllText((Join-Path $tmpAgent 'mcp.json'), '{"mcpServers":{}}', (New-Object Text.UTF8Encoding $false))
                    & $idaInstall -IdaRoot $idaRoot -SkipPip:$SkipDeps 2>&1 | ForEach-Object { Write-Info "$_" }
                } catch {
                    Write-Warn "IDA 插件安装脚本失败（idalib 模式不受影响）：$($_.Exception.Message)"
                } finally {
                    $env:SEEP_AGENT_DIR = $savedAgent
                    Remove-Item -LiteralPath $tmpAgent -Recurse -Force -ErrorAction SilentlyContinue
                }
            }
            $rootPointer = Join-Path $env:SEEP_TOOLS_DIR 'ida_root.txt'
            if (-not (Test-Path -LiteralPath $rootPointer)) {
                try {
                    $toolsRoot = Split-Path -Parent $rootPointer
                    if (-not (Test-Path -LiteralPath $toolsRoot)) { New-Item -ItemType Directory -Path $toolsRoot -Force | Out-Null }
                    [IO.File]::WriteAllText($rootPointer, $idaRoot, (New-Object Text.UTF8Encoding $false))
                    Write-Ok "已登记 IDA 安装目录：$rootPointer"
                } catch {
                    Write-Warn "IDA 目录登记失败（不影响 MCP）：$($_.Exception.Message)"
                }
            }
            # 无界面 idalib 模式：不弹 IDA 窗口、不需要点插件；引擎自带 worker 管理。
            $wheel = Get-ChildItem -LiteralPath (Join-Path $idaRoot 'idalib/python') -Filter 'idapro-*.whl' -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($wheel) {
                $idaproOk = $false
                try {
                    & $script:KettuPython -W ignore -c 'import idapro' *> $null
                    $idaproOk = ($LASTEXITCODE -eq 0)
                } catch { $idaproOk = $false }
                if (-not $idaproOk) {
                    if ($SkipDeps) {
                        Write-Warn '缺 idapro（idalib 轮子），已跳过安装（-SkipDeps）'
                    } else {
                        Write-Info '安装 idalib 的 idapro 轮子...'
                        & $script:KettuPython -m pip install --quiet $wheel.FullName 2>&1 | ForEach-Object { Write-Info $_ }
                    }
                }
            }
            $services['seep-ida'] = [ordered]@{
                command = $script:KettuPython
                args    = @('-m', 'ida_pro_mcp.idalib_supervisor', '--stdio')
                env     = [ordered]@{ SEEP_IDA_DIR = $idaRoot }
            }
            Write-Ok 'seep-ida：idalib 无界面模式（idb_open 即用，无需打开 IDA）'
        } else {
            Write-Info '未检测到 IDA（SEEP_IDA_ROOT / -IdaRoot 未设置或目录无 ida.exe），跳过 seep-ida'
        }
    }

    # 可选 MCP 套件（setup/mcp-kit.json）：探测命中就并入同一份 $services，
    # Pi 的 mcp.json 与 Kettu 的 add 文件因此自动同源。
    $kitPath = Join-Path $Repo 'setup/mcp-kit.json'
    if (Test-Path -LiteralPath $kitPath) {
        $kit = [IO.File]::ReadAllText($kitPath, [Text.Encoding]::UTF8) | ConvertFrom-Json
        foreach ($entry in $kit.entries) {
            if (-not $entry.available) { Write-Info "套件 $($entry.id)：未启用"; continue }
            $hit = $false
            foreach ($pattern in $entry.detect) {
                $value = ($pattern -replace '\{tools\}', $env:SEEP_TOOLS_DIR)
                if (Test-Path -LiteralPath $value) { $hit = $true; break }
            }
            if (-not $hit) { Write-Info "套件 $($entry.id)：本机未检测到对应软件，跳过"; continue }
            if (-not $script:KettuMcpReady) { Write-Info "套件 $($entry.id)：Python 不可用，跳过"; continue }
            $argsList = @()
            foreach ($a in $entry.args) { $argsList += (Join-Path $Repo $a) }
            $services[$entry.id] = [ordered]@{ command = $script:KettuPython; args = $argsList }
            Write-Ok "套件 $($entry.id)：已并入服务清单"

            if ($entry.id -eq 'x64dbg') {
                $x64dir = Join-Path $env:SEEP_TOOLS_DIR 'x64dbg/release/x64'
                $plugins = Join-Path $x64dir 'plugins'
                New-Item -ItemType Directory -Path $plugins -Force | Out-Null
                $vendored = Join-Path $Repo 'Tool/mcp/Tool/safe/x64dbg-mcp/x64dbg-MCP-Server.dp64'
                $installed = Join-Path $plugins 'x64dbg-MCP-Server.dp64'
                if ((Test-Path -LiteralPath $vendored) -and -not (Test-Path -LiteralPath $installed)) {
                    Copy-Item -LiteralPath $vendored -Destination $installed -Force
                    Write-Ok 'x64dbg MCP 插件已部署'
                } elseif (Test-Path -LiteralPath $installed) {
                    Write-Info 'x64dbg MCP 插件已存在，保留现有版本'
                }
                $cfg = Join-Path $x64dir 'mcp_config.json'
                if (-not (Test-Path -LiteralPath $cfg)) {
                    $token = [guid]::NewGuid().ToString('N')
                    $payload = [ordered]@{ IpAddress = '127.0.0.1'; Port = 9094; AutoStart = $true; AuthToken = $token }
                    [IO.File]::WriteAllText($cfg, (ConvertTo-Json -InputObject $payload -Compress), (New-Object Text.UTF8Encoding $false))
                    Write-Ok 'x64dbg MCP 配置已生成（回环 + 随机 token）'
                }
                $autostart = Join-Path $Repo 'setup/x64dbg-autostart.ps1'
                if (Test-Path -LiteralPath $autostart) {
                    & powershell -NoProfile -ExecutionPolicy Bypass -File $autostart -Action register -Python $script:KettuPython 2>&1 | ForEach-Object { Write-Info $_ }
                }
            }
        }
    }

    return $services
}

function Write-KettuMcpConfigs([System.Collections.IDictionary]$Services) {
    $addMcp = [ordered]@{}
    foreach ($name in $services.Keys) {
        $servers = [ordered]@{}
        $servers[$name] = [ordered]@{ command = $services[$name].command; args = @($services[$name].args) }
        $cfg = ConvertTo-Json -InputObject ([ordered]@{ mcpServers = $servers }) -Depth 10 -Compress
        $addMcp[$name] = $cfg
    }
    $addMcpPath = Join-Path $stateStage 'kettu-mcp-add.json'
    [IO.File]::WriteAllText($addMcpPath, (ConvertTo-Json -InputObject $addMcp -Depth 10), (New-Object Text.UTF8Encoding $false))
    return (Join-Path $StateDir 'kettu-mcp-add.json')
}

function Invoke-ConfigGuard([System.Collections.IDictionary]$Services) {
    $OutputEncoding = [Text.UTF8Encoding]::new($false)
    $helper = Join-Path $Repo 'setup\mcp-merge.py'
    $json = ConvertTo-Json -InputObject @{ mcpServers = $Services } -Depth 10 -Compress
    $result = $json | & $script:KettuPython -I -B $helper protect-pi $AgentDir
    if ($LASTEXITCODE -ne 0 -or $result -ne 'OK') { throw 'Pi 配置保护失败，请检查 mcp.json。' }
}

Write-Host @'
================================================================
  SEEP Reverse Lab — Kettu Bot 安装（上游最小路线）
  只新增安装流程；原作者文件全部保持原样。
================================================================
'@ -ForegroundColor White

Write-Step '解析 Python/Node 与依赖'
$script:KettuPython = Resolve-KettuPython
Write-Ok "Python: $script:KettuPython"
# 在依赖步骤之前先拒绝损坏的用户文件；服务清单生成后再核对同名启动项。
if (Test-Path -LiteralPath (Join-Path $AgentDir 'mcp.json')) { Invoke-ConfigGuard @{} }
$script:KettuMcpReady = Initialize-KettuMcpDependency $script:KettuPython
$nodeCmd = Get-Command node -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if ($nodeCmd) { Write-Ok "Node: $($nodeCmd.Source)" }
if (-not $SkipDeps) { Ensure-Dependencies } else { Write-Info '已指定 -SkipDeps，跳过离线包解压与 js-reverse 构建' }

$services = Get-KettuMcpServices
if ($services.Count) { Invoke-ConfigGuard $services }
$stageName = 'pi-files-' + [guid]::NewGuid().ToString('N')
$stage = Join-Path ([IO.Path]::GetTempPath()) $stageName
$piStage = Join-Path $stage 'pi'
$stateStage = Join-Path $stage 'state'
$manifest = if ($SkipSkills) { $null } else { Join-Path $StateDir 'shared-skills-manifest.json' }
$skillsStatus = if ($SkipSkills) { '已按 -SkipSkills 跳过共享技能' } else { "共享技能目录：$SharedSkillsDir" }
$mcpNames = @($services.Keys)
New-Item -ItemType Directory -Path $stage -ErrorAction Stop | Out-Null
try {
    New-Item -ItemType Directory -Path $stateStage | Out-Null
    Prepare-PiLayer
    $addMcpPath = Write-KettuMcpConfigs $services

    # These fields describe the protected file batch only. Never infer host status from it.
    $skipped = @()
    if ($SkipDeps) { $skipped += 'SkipDeps' }
    if ($SkipSkills) { $skipped += 'SkipSkills' }
    if ($SkipIda) { $skipped += 'SkipIda' }
    if ($SkipInventory) { $skipped += 'SkipInventory' }
    if (-not $script:KettuMcpReady) { $skipped += 'python_dependency_unavailable' }
    if (-not $nodeCmd) { $skipped += 'node_unavailable' }
    if (-not $mcpNames.Count) { $skipped += 'no_services_selected' }
    $summary = [ordered]@{
        config_generated = [bool]$mcpNames.Count
        pi_merge = if ($mcpNames.Count) { 'merged_or_preserved' } else { 'skipped' }
        host_registration = 'not_checked'
        host_callable = 'not_tested'
        skipped_reasons = $skipped
        recovery = '按安装收据预览卸载；按同批备份逐根恢复，见 INSTALL-KETTU.md 第 6 至 8 节。'
        route = 'kettu-bot-upstream-minimal'
        repo_root = $Repo
        agent_dir = $AgentDir
        shared_skills_dir = $SharedSkillsDir
        state_root = $StateRoot
        python = $script:KettuPython
        degraded = -not $script:KettuMcpReady
        mcp_services = $mcpNames
        node = if ($nodeCmd) { $nodeCmd.Source } else { $null }
        installed_at = (Get-Date).ToString('s')
        mcp_add_file = $addMcpPath
        agent_receipt = Join-Path $AgentDir '.seep-install-receipt.json'
        shared_receipt = if ($SkipSkills) { $null } else { Join-Path $SharedSkillsDir '.seep-install-receipt.json' }
        shared_skills_manifest = $manifest
        tool_inventory = if (-not (Test-Path -LiteralPath (Join-Path $piStage 'seep-inventory\tool_inventory.py') -PathType Leaf)) { $null } else { Join-Path $AgentDir 'seep-inventory\tool_inventory.py' }
        pi_mcp = if ($mcpNames.Count) { Join-Path $AgentDir 'mcp.json' } else { $null }
    }
    $summaryPath = Join-Path $StateDir 'install-summary.json'
    [IO.File]::WriteAllText((Join-Path $stateStage 'install-summary.json'), (ConvertTo-Json -InputObject $summary -Depth 10), (New-Object Text.UTF8Encoding $false))

    $pythonStatus = if ($script:KettuMcpReady) { 'Python 可导入 mcp' } else { '降级：缺少 mcp，已按 -SkipDeps 跳过 seep 服务配置' }
    $serviceStatus = if ($summary.config_generated) {
        "已生成配置：$($summary.mcp_services -join '、')；Pi 已合并或保留原项。"
    } else {
        '本次没有可登记的服务，跳过 MCP 登记。'
    }
    $skips = if ($summary.skipped_reasons.Count) { $summary.skipped_reasons -join '、' } else { '无显式跳过项' }
    $nextSteps = @"
# 安装记录与恢复

$skillsStatus。$pythonStatus。

- 配置：$serviceStatus
- 跳过或降级原因：$skips
- 宿主登记：未核对（$($summary.host_registration)）；实际调用：未测试（$($summary.host_callable)）。
- 本地收据：$($summary.agent_receipt)
- 恢复：$($summary.recovery)
- 维护：本地重装与原作者更新是独立操作。先按 fork/README.md 核对固定提交和影响范围，不自动合并浮动分支。
"@
    $nextPath = Join-Path $StateDir 'kettu-next-steps.md'
    [IO.File]::WriteAllText((Join-Path $stateStage 'kettu-next-steps.md'), $nextSteps, (New-Object Text.UTF8Encoding $false))

    $helper = Join-Path $Repo 'setup\install_receipt.py'
    $options = @('staged', '--agent', $AgentDir, '--stage', $stage, '--state', $StateRoot)
    if (-not $SkipSkills) { $options += @('--shared', $SharedSkillsDir, '--source', (Join-Path $ToolDir 'skill')) }
    $defaults = ConvertTo-Json -InputObject @{ mcpServers = $services } -Depth 10 -Compress
    $OutputEncoding = [Text.UTF8Encoding]::new($false)
    $result = $defaults | & $script:KettuPython -I -B $helper @options
    if ($LASTEXITCODE -ne 0 -or $result -isnot [string] -or $result -cne 'OK') { throw '安装文件校验或写入失败，请核对冲突路径和备份。' }
} finally {
    $resolved = (Get-Item -LiteralPath $stage -Force).FullName
    if ($resolved -eq [IO.Path]::GetFullPath($stage) -and [IO.Path]::GetFileName($resolved) -eq $stageName) {
        # 只清理本轮创建的临时目录，拒绝替换成链接的目录。
        if (-not ((Get-Item -LiteralPath $resolved -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            Remove-Item -LiteralPath $resolved -Recurse -Force
        }
    }
}

Write-Host ''
if ($script:KettuMcpReady) { Write-Ok $pythonStatus } else { Write-Warn $pythonStatus }
Write-Host "Pi 提示词/扩展: $AgentDir"
Write-Host $skillsStatus
Write-Host $serviceStatus
Write-Host "MCP 登记配置:   $addMcpPath"
Write-Host "后续清单:       $nextPath"
Write-Host "安装摘要:       $summaryPath"

# 套件项冒烟：真的发一次 initialize，确认“能起 + 能回应”，不是只看文件在不在。
$smoke = Join-Path $Repo 'Tool/scripts/mcp_smoke.py'
if ((Test-Path -LiteralPath $smoke) -and $script:KettuMcpReady) {
    $smokeRows = @()
    foreach ($id in @('ghidra', 'x64dbg')) {
        if ($services.Contains($id)) {
            $cmd = @($services[$id].command) + @($services[$id].args)
            $out = & $script:KettuPython -I -B $smoke --name $id --timeout 90 -- @cmd 2>&1
            $code = $LASTEXITCODE
            $out | ForEach-Object { Write-Host "   $_" }
            $smokeRows += [ordered]@{ id = $id; exit = $code; detail = ($out -join ' ').Trim() }
        }
    }
    if ($smokeRows.Count) {
        try {
        $piDoc = if (Test-Path -LiteralPath (Join-Path $AgentDir 'mcp.json')) {
            [IO.File]::ReadAllText((Join-Path $AgentDir 'mcp.json'), [Text.Encoding]::UTF8) | ConvertFrom-Json
        }
        if ($piDoc -and $piDoc.mcpServers) {
            $managed = @{}
            foreach ($n in @('seep','seep-js-reverse','seep-playwright','seep-ida','ghidra','x64dbg')) {
                if ($piDoc.mcpServers.PSObject.Properties.Name -contains $n) { $managed[$n] = $piDoc.mcpServers.$n }
            }
            [IO.File]::WriteAllText($env:SEEP_MCP_BASELINE, (ConvertTo-Json -InputObject @{ mcpServers = $managed } -Depth 10),
                (New-Object Text.UTF8Encoding $false))
        }
    } catch { Write-Warn "基线写入失败：$($_.Exception.Message)" }
    [IO.File]::WriteAllText((Join-Path $StateDir 'mcp-smoke.json'), (ConvertTo-Json -InputObject $smokeRows -Depth 4), (New-Object Text.UTF8Encoding $false))
        if (@($smokeRows | Where-Object { $_.exit -ne 0 }).Count) {
            Write-Warn '有套件冒烟失败：见 state/mcp-smoke.json；Pi 侧仍可用，但 Kettu 注册前请先修好。'
        }
    }
}

Write-Info "外部工具目录: $env:SEEP_TOOLS_DIR"

# 外部工具缺件清单：按 setup/tool-registry.json 解析，列出「还缺什么 + 免费/付费 + 装法」。
Write-Step '外部工具缺件清单（按 tool-registry 解析）'
$requirementsReport = Join-Path $StateDir 'requirements-report.json'
$requirementsScript = Join-Path $Repo 'setup/check-requirements.py'
if (Test-Path -LiteralPath $requirementsScript) {
    & $script:KettuPython -I -B $requirementsScript --repo $Repo --write $requirementsReport 2>&1 |
        ForEach-Object { Write-Host "   $_" }
    Write-Host "缺件报告:     $requirementsReport"
} else {
    Write-Info '未找到 setup/check-requirements.py，跳过缺件清单'
}

# 首次登记仓内工具库存（list 才会有 jadx/apktool/radare2）
$inventory = Join-Path $AgentDir 'seep-inventory\tool_inventory.py'
if ((Test-Path -LiteralPath $inventory) -and $script:KettuMcpReady) {
    Write-Step '登记仓内工具库存'
    foreach ($rel in @('Tool/mcp/Tool/safe/radare2', 'Tool/mcp/Tool/safe/jadx', 'Tool/mcp/Tool/safe/apktool')) {
        $dir = Join-Path $Repo $rel
        if (Test-Path -LiteralPath $dir) {
            & $script:KettuPython -I -B $inventory --data-root $AgentDir scan $dir 2>&1 | Out-Null
        }
    }
    Write-Ok '库存已登记（radare2 / jadx / apktool）'
}

# 自动补免费工具（默认关闭；-AutoInstallTools 才执行）
$ensureScript = Join-Path $Repo 'setup/ensure-tools.py'
if ($AutoInstallTools -and (Test-Path -LiteralPath $ensureScript)) {
    Write-Step '自动安装缺失的免费外部工具'
    & $script:KettuPython -I -B $ensureScript --repo $Repo --missing --apply --agent $AgentDir 2>&1 |
        ForEach-Object { Write-Host "   $_" }
} elseif ($AutoInstallTools) {
    Write-Warn '未找到 setup/ensure-tools.py，跳过自动安装'
}

# Kettu 库的注册只能由 MCP 工具完成（安装器没有 API）：这里只列出需要注册的条目。
if ($mcpNames.Count -gt 0) {
    Write-Step "Kettu 库待注册服务（$($mcpNames.Count) 项）"
    Write-Info ("  " + ($mcpNames -join '、'))
    Write-Info "  在 Kettu 会话里让智能体按 state/kettu-mcp-add.json 逐项 add_mcp_server；"
    Write-Info "  Pi 侧无需注册（已写入 $AgentDir\mcp.json）。"
}
