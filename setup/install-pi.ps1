#Requires -Version 5.1
<#
  Seep Lab —— 一键配置 Pi Agent 运行环境 (加强版)
  包含：
    1. 预检、备份并合并 mcp.json 与 settings.json
    2. 同步 10 个 Skill
    3. 同步提示词与安全放行扩展
    4. 安装扩展包
#>
[CmdletBinding()]
param(
    [switch]$SkipPackages
)

$ErrorActionPreference = 'Continue'
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root      = Split-Path -Parent $ScriptDir
$NormalizedRoot = $Root.Replace('\', '/')
$ToolDir   = Join-Path $Root 'Tool'
# 在调用目录固定根路径，允许首次安装时目录尚不存在。
$AgentDir = if ($env:SEEP_AGENT_DIR) {
    $env:SEEP_AGENT_DIR
} elseif ($env:PI_CODING_AGENT_DIR) {
    $env:PI_CODING_AGENT_DIR
} else {
    $profileDir = if ($env:USERPROFILE) { $env:USERPROFILE } else { $env:HOME }
    if ([string]::IsNullOrWhiteSpace($profileDir)) { throw '无法确定用户目录' }
    Join-Path $profileDir '.pi\agent' -ErrorAction Stop
}
if ([string]::IsNullOrWhiteSpace($AgentDir)) { throw 'Agent 目录不能为空白' }
$provider = $drive = $null
$AgentDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath(
    $AgentDir, [ref]$provider, [ref]$drive)
if ($provider.Name -ne 'FileSystem') { throw 'Agent 目录必须是文件系统路径' }
$SkillsDir = Join-Path $AgentDir 'skills'
$ExtDir    = Join-Path $AgentDir 'extensions'

function Write-Ok($m)   { Write-Host "    [OK] $m" -ForegroundColor Green }
function Write-Warn($m) { Write-Host "    [!!] $m" -ForegroundColor Yellow }
function Write-Info($m) { Write-Host "    [..] $m" -ForegroundColor Gray }

# 解析「真正装了 mcp 库」的解释器并写绝对路径进 mcp.json。
# 为什么不能直接写 "python"：用户机器上 `python` 可能指向没装 mcp 的解释器
# （例如系统 Python 3.10 / 商店版 / conda base），服务端会一启动就 ImportError，
# 而这类故障在体检里只表现为「MCP 服务没连上」，排查成本很高。
function Resolve-SeepPython {
    $cands = @()
    if ($env:SEEP_PYTHON) { $cands += $env:SEEP_PYTHON }
    foreach ($v in @(
            (Join-Path $AgentDir 'seep-venv\Scripts\python.exe'),
            (Join-Path $AgentDir 'seep-venv/bin/python')
        )) {
        if (Test-Path -LiteralPath $v) { $cands += $v }
    }
    $onPath = Get-Command python -ErrorAction SilentlyContinue
    if ($onPath) { $cands += $onPath.Source }
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        foreach ($ver in @('3.12', '3.11', '3.13', '3.10')) {
            try {
                $cand = & py "-$ver" -c "import sys; print(sys.executable)" 2>$null
                if ($LASTEXITCODE -eq 0 -and $cand) { $cands += $cand.Trim() }
            } catch { }
        }
    }

    foreach ($c in ($cands | Select-Object -Unique)) {
        if (-not (Test-Path -LiteralPath $c)) { continue }
        try {
            & $c -c "import mcp" 2>$null | Out-Null
            if ($LASTEXITCODE -eq 0) { return (Resolve-Path -LiteralPath $c).Path }
        } catch { }
    }
    return $null
}

Write-Host "`n  === Pi Agent 环境配置 ===" -ForegroundColor Cyan

$savedSeepDir = $env:SEEP_AGENT_DIR
$savedPiDir = $env:PI_CODING_AGENT_DIR
try {
    $env:SEEP_AGENT_DIR = $AgentDir
    $env:PI_CODING_AGENT_DIR = $AgentDir

# 挂载核心 seep MCP
$seepServerPy = "$NormalizedRoot/Tool/mcp/seep_mcp_server.py"
$seepPython = Resolve-SeepPython
if (-not $seepPython) {
    $seepPython = 'python'
    Write-Warn '未找到已安装 mcp 库的 Python 解释器，mcp.json 暂写 "python"。'
    Write-Warn '请先运行: powershell -File setup\install-python.ps1，然后重跑本脚本。'
}
else {
    Write-Ok "seep MCP 解释器: $seepPython"
}
$seepEntry = [PSCustomObject]@{
    command = $seepPython
    args    = @($seepServerPy)
    env     = [PSCustomObject]@{
        PYTHONIOENCODING = "utf-8"
    }
    transport = "stdio"
}
# 挂载 js-reverse
$jsReverseEntry = [PSCustomObject]@{
    command   = "npx"
    args      = @("-y", "js-reverse-mcp")
    transport = "stdio"
    lifecycle = "lazy"
}
$playwrightEntry = [PSCustomObject]@{
    command   = "npx"
    args      = @("-y", "@playwright/mcp@latest", "--extension")
    env       = [PSCustomObject]@{
        PLAYWRIGHT_MCP_EXTENSION_TOKEN = "<YOUR_PLAYWRIGHT_TOKEN>"
    }
    transport = "stdio"
    lifecycle = "eager"
}

$packages = @(
    'npm:pi-open-tui',
    'npm:pi-web-access',
    'npm:@juicesharp/rpiv-todo',
    'npm:@narumitw/pi-btw',
    'npm:@narumitw/pi-plan-mode',
    'npm:@narumitw/pi-usage',
    'npm:pi-mcp-extension',
    'npm:@smoose/pi-themes',
    'npm:pi-tool-display',
    'npm:@juicesharp/rpiv-ask-user-question',
    'npm:pi-playwright',
    'npm:pi-goal-x'
)

$configPython = $seepPython
if ($seepPython -eq 'python' -and $env:SEEP_PYTHON) { $configPython = $env:SEEP_PYTHON }
$defaults = [ordered]@{
    mcpServers = [ordered]@{
        seep = $seepEntry
        'js-reverse' = $jsReverseEntry
        playwright = $playwrightEntry
    }
    packages = $packages
}

function Invoke-ConfigGuard([switch]$Apply) {
    $ErrorActionPreference = 'Stop'
    $OutputEncoding = [Text.UTF8Encoding]::new($false)
    $helper = Join-Path $ScriptDir 'mcp-merge.py'
    $options = if ($Apply) { @('--backup-dir', $backup) }
    $json = ConvertTo-Json -InputObject $defaults -Depth 10 -Compress
    $result = $json | & $configPython -I -B $helper protect-pi $AgentDir @options
    if ($LASTEXITCODE -ne 0 -or $result -ne 'OK') { throw 'Pi 配置保护失败，请检查 mcp.json 和 settings.json。' }
}

# 首先校验两个原件，冲突时连备份和安装目录也不创建。
Invoke-ConfigGuard

# ---------------------------------------------------------------- 1. 目录与备份
foreach ($d in @($AgentDir, $SkillsDir, $ExtDir)) {
    if (-not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null }
}

$backup = Join-Path $AgentDir ("backup-" + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
$needBackup = @('SYSTEM.md', 'AGENTS.md', 'mcp.json', 'settings.json')
$hasOld = $false
foreach ($f in $needBackup) {
    if (Test-Path -LiteralPath (Join-Path $AgentDir $f)) { $hasOld = $true; break }
}
if ($hasOld) {
    New-Item -ItemType Directory -Path $backup -ErrorAction Stop | Out-Null
    $n = 0
    foreach ($f in $needBackup) {
        $p = Join-Path $AgentDir $f
        if (Test-Path -LiteralPath $p) {
            Copy-Item -LiteralPath $p -Destination $backup -ErrorAction Stop
            $n++
        }
    }
    Write-Ok "已安全备份原有配置 ($n 个文件) -> $backup"
}

Invoke-ConfigGuard -Apply
Write-Ok 'mcp.json 与 settings.json 校验及合并完成'

# ---------------------------------------------------------------- 2. Skill 同步
$srcSkills = Join-Path $ToolDir 'skill'
if (Test-Path $srcSkills) {
    foreach ($s in (Get-ChildItem $srcSkills -Directory)) {
        if ($s.Name -eq 'safe-skills') {
            foreach ($sub in (Get-ChildItem $s.FullName -Directory)) {
                $dst = Join-Path $SkillsDir $sub.Name
                if (Test-Path -LiteralPath $dst) { Remove-Item -LiteralPath $dst -Recurse -Force }
                Copy-Item $sub.FullName $dst -Recurse -Force
            }
            Write-Ok "safe-skills 5 组 -> $SkillsDir"
        } elseif ($s.Name -ne 'update') {
            $dst = Join-Path $SkillsDir $s.Name
            if (Test-Path -LiteralPath $dst) { Remove-Item -LiteralPath $dst -Recurse -Force }
            Copy-Item $s.FullName $dst -Recurse -Force
            Write-Ok "skill: $($s.Name)"
        }
    }
} else { Write-Warn "未找到 $srcSkills" }

# ---------------------------------------------------------------- 3. 提示词 + 扩展
$srcPrompt = Join-Path $ToolDir 'prompts'
$srcSystem = Join-Path $srcPrompt 'SYSTEM.md'
if (Test-Path $srcSystem) {
    # 存为 seep-system.md 供扩展按会话动态加载，避免替换全局默认提示词污染日常对话
    Copy-Item $srcSystem (Join-Path $AgentDir 'seep-system.md') -Force
    $oldSystem = Join-Path $AgentDir 'SYSTEM.md'
    if (Test-Path -LiteralPath $oldSystem) { Remove-Item -LiteralPath $oldSystem -Force }
    Write-Ok "prompt: seep-system.md (会话按需加载)"
}
$srcAgents = Join-Path $srcPrompt 'AGENTS.md'
if (Test-Path $srcAgents) {
    Copy-Item $srcAgents (Join-Path $AgentDir 'AGENTS.md') -Force
    Write-Ok "prompt: AGENTS.md"
}
$srcExt = Join-Path $srcPrompt 'extensions'
if (Test-Path $srcExt) {
    foreach ($f in (Get-ChildItem $srcExt -Filter '*.ts')) {
        Copy-Item $f.FullName (Join-Path $ExtDir $f.Name) -Force
        Write-Ok "extension: $($f.Name)"
    }
}

# ---------------------------------------------------------------- 4. 安装扩展包
if (-not $SkipPackages) {
    $pi = Get-Command pi -ErrorAction SilentlyContinue
    if ($pi) {
        Write-Info 'pi update --extensions ...'
        & pi update --extensions 2>&1 | ForEach-Object { Write-Info $_ }
        if ($LASTEXITCODE -eq 0) { Write-Ok 'pi 扩展包已更新' }
        else { Write-Warn 'pi update 失败，可稍后手动执行：pi update --extensions' }
    } else {
        Write-Warn '未找到 pi 命令，跳过扩展包更新'
    }
}

exit 0
} finally {
    $env:SEEP_AGENT_DIR = $savedSeepDir
    $env:PI_CODING_AGENT_DIR = $savedPiDir
}
