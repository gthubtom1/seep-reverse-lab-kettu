#Requires -Version 5.1
<#
  Seep Lab —— 一键配置 Pi Agent 运行环境 (加强版)
  包含：
    1. 预检配置与普通文件
    2. 同批备份并写入配置、技能、提示词和扩展
    3. 安装扩展包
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

function Invoke-PiInstall {
    $ErrorActionPreference = 'Stop'
    $OutputEncoding = [Text.UTF8Encoding]::new($false)
    $receipt = Join-Path $ScriptDir 'install_receipt.py'
    $merge = Join-Path $ScriptDir 'mcp-merge.py'
    $json = ConvertTo-Json -InputObject $defaults -Depth 10 -Compress

    $result = & $configPython -IB $receipt pi --agent $AgentDir --source $ToolDir --check
    if ($LASTEXITCODE -ne 0 -or $result -isnot [string] -or $result -cne 'OK') {
        throw 'Pi 普通文件预检失败，已停止安装。'
    }
    $result = $json | & $configPython -I -B $merge protect-pi $AgentDir
    if ($LASTEXITCODE -ne 0 -or $result -isnot [string] -or $result -cne 'OK') {
        throw 'Pi 配置预检失败，请检查 mcp.json 和 settings.json。'
    }

    # 两次管道使用同一份 UTF-8 默认配置，只有本次调用写入用户目录。
    $result = $json | & $configPython -IB $receipt pi --agent $AgentDir --source $ToolDir --defaults
    if ($LASTEXITCODE -ne 0 -or $result -isnot [string] -or $result -cne 'OK') {
        throw 'Pi 配置与普通文件写入失败，已停止安装。'
    }
}

Invoke-PiInstall
Write-Ok 'Pi 配置与普通文件同步完成'

# ---------------------------------------------------------------- 3. 安装扩展包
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
