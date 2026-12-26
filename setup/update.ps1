#Requires -Version 5.1
<#
  默认和 -Check 只查询本地版本与工作树，-DryRun 只预演。
  原作者跟踪由维护者手动确认来源、固定完整提交后用 fork/check.py 只读比对。
  -ReinstallLocal（兼容 -NoPull）明确选择当前目录内容，沿用原有重装和校验流程。
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [Alias('NoPull')][switch]$ReinstallLocal,
    [switch]$Check,
    [switch]$SkipVerify,
    [switch]$WithTools,
    [switch]$SkipCapabilities,
    [switch]$CheckCapabilities,  # 兼容旧参数，报告未测并返回 1
    [string]$IdaRoot = ''
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$ScriptDir = $PSScriptRoot
$Root = Split-Path -Parent $ScriptDir
$VersionFile = Join-Path $Root 'VERSION'

function Show-LocalStatus {
    if (-not (Test-Path -LiteralPath (Join-Path $Root '.git'))) {
        Write-Info '非 Git 目录（可能为 ZIP），仅显示本地版本。'
        return
    }

    # status 的分支统计只反映本地引用。禁用可选索引写入和按需取回对象。
    $oldProtocols = $env:GIT_ALLOW_PROTOCOL
    $oldLazyFetch = $env:GIT_NO_LAZY_FETCH
    try {
        $env:GIT_ALLOW_PROTOCOL = 'none'
        $env:GIT_NO_LAZY_FETCH = '1'
        $gitArgs = @('--no-optional-locks', '-c', 'core.fsmonitor=false', '-C', $Root,
                     'status', '--porcelain=v2', '--branch', '--ahead-behind', '--untracked-files=normal')
        $status = @(& git @gitArgs)
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    } finally {
        $env:GIT_ALLOW_PROTOCOL = $oldProtocols
        $env:GIT_NO_LAZY_FETCH = $oldLazyFetch
    }
    if (-not ($status -match '^# branch\.oid ')) { throw '无法确认本地 Git 状态' }
    foreach ($line in $status) {
        if ($line -match '^# branch\.oid (.+)$') { Write-Info "本地 HEAD：$($Matches[1])" }
        if ($line -match '^# branch\.ab \+([0-9]+) -([0-9]+)$') {
            Write-Info "相对本地跟踪引用：领先 $($Matches[1])，落后 $($Matches[2])"
            if ([int]$Matches[1] -gt 0 -and [int]$Matches[2] -gt 0) { Write-Info '历史已分叉。' }
        }
    }
    if (-not ($status -match '^# branch\.ab ')) { Write-Info '无可用跟踪引用。' }
    if ($status -match '^[^#]') { Write-Info '工作树有本地改动。' }
}

$script:Warnings = @()
$script:Failures = @()
$script:ExitCode = 0

function Write-Step($m) { Write-Host "`n>>> $m" -ForegroundColor Cyan }
function Write-Ok($m)   { Write-Host "    [OK] $m" -ForegroundColor Green }
function Write-Warn2($m) { Write-Host "    [!!] $m" -ForegroundColor Yellow; $script:Warnings += $m }
function Write-Info($m) { Write-Host "    [..] $m" -ForegroundColor Gray }
function Write-Fail($m) { Write-Host "    [FAIL] $m" -ForegroundColor Red }

# 避免未显式 exit 的子脚本继承上一步的退出码。
function Invoke-UpdateScript {
    param([string]$Path, [hashtable]$Parameters = @{})
    $ErrorActionPreference = 'Stop'
    $global:LASTEXITCODE = 0
    $savedSeepDir = $env:SEEP_AGENT_DIR
    $savedPiDir = $env:PI_CODING_AGENT_DIR
    try {
        $env:SEEP_AGENT_DIR = $AgentDir
        $env:PI_CODING_AGENT_DIR = $AgentDir
        & $Path @Parameters | Out-Host
        $succeeded = $?
        $code = $LASTEXITCODE
        if ($code -ne 0) { return $code }
        if (-not $succeeded) { return 1 }
        return 0
    } catch {
        Write-Fail "子脚本执行失败: $Path : $_"
        return 1
    } finally {
        $env:SEEP_AGENT_DIR = $savedSeepDir
        $env:PI_CODING_AGENT_DIR = $savedPiDir
    }
}

function Add-UpdateFailure([string]$Step, [int]$Code = 1) {
    $script:Failures += "$Step (exit $Code)"
    if ($script:ExitCode -eq 0) { $script:ExitCode = $Code }
}

function Get-Version {
    if (Test-Path -LiteralPath $VersionFile) {
        $value = [string](Get-Content -LiteralPath $VersionFile -Raw -Encoding UTF8)
        if ($value.Trim()) { return $value.Trim() }
    }
    return 'unknown'
}

if ($DryRun) {
    Write-Info '[DRY RUN] 仅预演。'
    if ($CheckCapabilities) { Write-Info '-CheckCapabilities 未测：原操作需要联网下载，已跳过。' }
    elseif ($ReinstallLocal -and -not $Check) {
        Write-Info '使用当前目录执行本地重装，核对服务名和文件时间戳。'
        if ($SkipVerify) { Write-Info '跳过自检（-SkipVerify）' } else { Write-Info '运行自检。' }
    } else { Write-Info '仅查询本地版本和工作树。' }
    exit 0
}
if ($CheckCapabilities) { Write-Fail '-CheckCapabilities 未测：原操作需要联网下载，已跳过。'; exit 1 }
if ($Check -and $ReinstallLocal) { Write-Fail '-Check 与 -ReinstallLocal / -NoPull 互斥。'; exit 2 }
if (-not $ReinstallLocal -and ($WithTools -or $IdaRoot -or $SkipVerify -or $SkipCapabilities)) {
    Write-Fail '重装选项需要显式指定 -ReinstallLocal 或 -NoPull。'
    exit 2
}

$version = Get-Version
Write-Info "本地版本：$version"
if (-not $ReinstallLocal) {
    Write-Info '仅查询本地状态，来源未确认。原作者跟踪请交由维护者确认来源，手动固定完整提交后用 fork/check.py 只读比对。'
    Write-Info '确认使用当前目录重装时，显式指定 -ReinstallLocal（兼容 -NoPull）。'
    Show-LocalStatus
    exit 0
}

Write-Step '1/6  本地重装，使用当前目录内容'
$AgentDir = if ($env:SEEP_AGENT_DIR) {
    $env:SEEP_AGENT_DIR
} elseif ($env:PI_CODING_AGENT_DIR) {
    $env:PI_CODING_AGENT_DIR
} elseif ($env:USERPROFILE) {
    Join-Path $env:USERPROFILE '.pi\agent'
} else {
    Join-Path $env:HOME '.pi/agent'
}
$AgentDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($AgentDir)
$ChangeLogFile = Join-Path $Root 'CHANGELOG.md'
$McpJson   = Join-Path $AgentDir 'mcp.json'

function Get-McpServerKeys {
    if (-not (Test-Path -LiteralPath $McpJson)) { return @() }
    try {
        $raw = [System.IO.File]::ReadAllText($McpJson, [System.Text.Encoding]::UTF8)
        # 必须用序数/字符比较：.NET 默认 StartsWith 的文化敏感比较会把 U+FEFF（BOM）
        # 当作可忽略字符，导致无 BOM 文件也被误判为“以 BOM 开头”。
        if ($raw.Length -gt 0 -and [int]$raw[0] -eq 0xFEFF) { $raw = $raw.Substring(1) }
        $obj = $raw | ConvertFrom-Json -ErrorAction Stop
        if ($obj.mcpServers) { return @($obj.mcpServers.PSObject.Properties.Name) }
    } catch {
        Write-Fail "无法读取 mcp.json，无法核对原有服务: $_"
        exit 1
    }
    return @()
}

# 记录重装前的服务名与文件时间戳
$beforeMcpKeys = @(Get-McpServerKeys)
Write-Info "更新前 mcp.json 中的 MCP 服务: $(if ($beforeMcpKeys.Count) { $beforeMcpKeys -join ', ' } else { '（无）' })"

$userDataFiles = @(
    (Join-Path $AgentDir 'models.json'),
    (Join-Path $AgentDir 'auth.json'),
    (Join-Path $AgentDir 'lab-mode.flag')
)
$userDataStamp = @{}
foreach ($f in $userDataFiles) {
    if (Test-Path -LiteralPath $f) {
        $userDataStamp[$f] = (Get-Item -LiteralPath $f).LastWriteTimeUtc.Ticks
    }
}
Write-Info "检查文件时间戳: $(($userDataFiles | ForEach-Object { Split-Path $_ -Leaf }) -join ', ')"

Write-Step '2/6  本地版本说明'

if (Test-Path $ChangeLogFile) {
    $lines = Get-Content $ChangeLogFile -Encoding UTF8
    $start = -1; $end = $lines.Count
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match '^##\s*\[') {
            if ($start -eq -1) { $start = $i } else { $end = $i; break }
        }
    }
    if ($start -ge 0) {
        Write-Host "`n  ---------- 本地版本摘要 ----------" -ForegroundColor Yellow
        $lines[$start..($end - 1)] | ForEach-Object { Write-Host "  $_" -ForegroundColor Gray }
        Write-Host "  --------------------------------------`n" -ForegroundColor Yellow
    }
}

# -----------------------------------------------------------------------------
# 3. 幂等增量同步
# -----------------------------------------------------------------------------
Write-Step '3/6  执行幂等增量同步（自动备份 + 保护自定义配置）'

# 注意：PowerShell 的数组 splatting (@arr) 不会把 '-Name' 解析为参数名，
# 会当成位置参数导致 ParameterBindingException，因此这里用显式命名参数调用。
$installParams = @{ NonInteractive = $true }
if ($IdaRoot -ne '') { $installParams['IdaRoot'] = $IdaRoot }
else                 { $installParams['SkipTools'] = $true }
if ($WithTools)          { $installParams['WithWeb'] = $true; $installParams['WithAndroid'] = $true }
if ($SkipCapabilities)   { $installParams['SkipCapabilities'] = $true }

$installExit = Invoke-UpdateScript -Path (Join-Path $ScriptDir 'install.ps1') -Parameters $installParams

if ($installExit -ne 0) {
    Add-UpdateFailure 'install.ps1' $installExit
    Write-Warn2 "install.ps1 返回码 $installExit，部分步骤可能未完成，请查看上方输出"
} else {
    Write-Ok '增量同步完成'
}

# -----------------------------------------------------------------------------
# 4. 核对服务名和文件时间戳
# -----------------------------------------------------------------------------
Write-Step '4/6  核对服务名和文件时间戳'

$afterMcpKeys = @(Get-McpServerKeys)
$lostKeys = @($beforeMcpKeys | Where-Object { $afterMcpKeys -notcontains $_ })
$addedKeys = @($afterMcpKeys | Where-Object { $beforeMcpKeys -notcontains $_ })

if ($lostKeys.Count -gt 0) {
    Add-UpdateFailure 'mcp-preservation'
    Write-Fail "检测到 MCP 服务丢失: $($lostKeys -join ', ')"
    Write-Info "请从备份目录恢复: $AgentDir\backup-*\mcp.json"
} else {
    if ($beforeMcpKeys.Count -gt 0) {
        Write-Ok "原有 MCP 服务名仍在（$($beforeMcpKeys.Count) 个: $($beforeMcpKeys -join ', ')）"
    } else {
        Write-Ok '重装前无服务名可比对'
    }
}
if ($addedKeys.Count -gt 0) {
    Write-Ok "新增 MCP 服务名: $($addedKeys -join ', ')"
} else {
    Write-Info '无新增 MCP 服务名'
}

$tampered = @()
foreach ($f in $userDataStamp.Keys) {
    if (-not (Test-Path -LiteralPath $f)) { $tampered += (Split-Path $f -Leaf); continue }
    if ((Get-Item -LiteralPath $f).LastWriteTimeUtc.Ticks -ne $userDataStamp[$f]) {
        $tampered += (Split-Path $f -Leaf)
    }
}
if ($tampered.Count -gt 0) {
    Add-UpdateFailure 'user-data-preservation'
    Write-Warn2 "以下文件缺失或修改时间有变化: $($tampered -join ', ')"
} else {
    Write-Info "已比对 $($userDataStamp.Count) 个文件的修改时间，未比对文件内容。"
}

# -----------------------------------------------------------------------------
# 5. 官方基准自检
# -----------------------------------------------------------------------------
if (-not $SkipVerify) {
    Write-Step '5/6  官方基准自检'
    $verifyExit = Invoke-UpdateScript -Path (Join-Path $ScriptDir 'verify.ps1') -Parameters @{ Detailed = $true }
    if ($verifyExit -eq 0) {
        Write-Ok '自检脚本返回 0'
    } else {
        Add-UpdateFailure 'verify.ps1' $verifyExit
        Write-Warn2 '自检存在未通过项，请查看上方红色标记'
    }
} else {
    Write-Step '5/6  官方基准自检（已跳过 -SkipVerify）'
}

# -----------------------------------------------------------------------------
# 6. 本地重装报告
# -----------------------------------------------------------------------------
Write-Step '6/6  本地重装报告'

Write-Host "`n================================================================================" -ForegroundColor White
if ($script:ExitCode -eq 0) {
    Write-Host "  本地重装完成：v$version" -ForegroundColor Green
} else {
    Write-Fail "本地重装失败：$($script:Failures -join ', ')"
}
Write-Host "================================================================================" -ForegroundColor White

if ($script:Warnings.Count -gt 0) {
    Write-Host "  关注项:" -ForegroundColor Yellow
    $script:Warnings | ForEach-Object { Write-Host "    - $_" -ForegroundColor Yellow }
    Write-Host ""
}

exit $script:ExitCode
