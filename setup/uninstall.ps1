#Requires -Version 5.1
<#
  Seep 逆向工程工作台 —— 一键卸载 (Uninstaller)
  ================================================================
  设计原则：**只移除工作台自己装的东西，绝不碰你的数据。**

  有安装收据时，仅通过收据助手预览、备份并移除匹配项。
  无安装收据时无法确认归属，预演和执行均保留所有文件、配置和备份。
  -Purge 和 -KeepLabFlag 仅供旧命令兼容。

  安全机制：
    · 默认交互确认；-Yes 跳过
    · 删除前备份到所选 Agent 目录的 backup-uninstall-<标识>/
    · -DryRun 只预览，不做任何修改
    · -Restore <备份目录> 反向恢复

  用法：
    powershell -ExecutionPolicy Bypass -File .\setup\uninstall.ps1 -DryRun
    powershell -ExecutionPolicy Bypass -File .\setup\uninstall.ps1
    powershell -ExecutionPolicy Bypass -File .\setup\uninstall.ps1 -Yes -KeepSkills
    powershell -ExecutionPolicy Bypass -File .\setup\uninstall.ps1 -Restore "$env:USERPROFILE\.pi\agent\backup-uninstall-20261011-120000"
#>
[CmdletBinding()]
param(
    [switch]$DryRun,          # 只显示将要做什么，不做任何修改
    [switch]$Yes,             # 跳过交互确认
    [switch]$KeepSkills,      # 保留已安装的技能
    [switch]$KeepPrompts,     # 保留 AGENTS.md / SYSTEM.md / extensions
    [switch]$KeepMcp,         # 保留 mcp.json 中的工作台条目
    [switch]$KeepPackages,    # 保留 settings.json 中工作台加入的 packages
    [switch]$KeepLabFlag,     # 保留 lab-mode.flag
    [switch]$Purge,           # 兼容旧参数，保留备份与配置
    [string]$Restore = ''     # 从指定备份目录恢复，而非卸载
)

$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

# 按调用者的 PowerShell 位置解析，避免 .NET 文件操作使用不同的工作目录。
function Resolve-SafeDirectory([string]$path) {
    if ([string]::IsNullOrWhiteSpace($path) -or $path -match '^[a-z]:$') {
        throw "目录路径无效: '$path'"
    }
    $provider = $drive = $null
    $full = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath(
        $path, [ref]$provider, [ref]$drive)
    if ($provider.Name -ne 'FileSystem' -or -not [IO.Directory]::GetParent($full) -or
        [IO.File]::Exists($full)) {
        throw "不能使用文件或根目录: $path"
    }
    return $full.TrimEnd([IO.Path]::DirectorySeparatorChar)
}

$AgentDir = if ($env:SEEP_AGENT_DIR) {
    $env:SEEP_AGENT_DIR
} elseif ($env:PI_CODING_AGENT_DIR) {
    $env:PI_CODING_AGENT_DIR
} else {
    $profileDir = if ($env:USERPROFILE) { $env:USERPROFILE } else { $env:HOME }
    if ([string]::IsNullOrWhiteSpace($profileDir)) { throw '无法确定用户目录' }
    Join-Path $profileDir '.pi\agent' -ErrorAction Stop
}
try {
    $AgentDir = Resolve-SafeDirectory $AgentDir
    if ($PSBoundParameters.ContainsKey('Restore')) {
        $Restore = Resolve-SafeDirectory $Restore
    }
} catch {
    Write-Error $_
    exit 1
}
function Write-Step($m)  { Write-Host "`n>>> $m" -ForegroundColor Cyan }
function Write-Ok($m)    { Write-Host "    [OK] $m" -ForegroundColor Green }
function Write-Warn2($m) { Write-Host "    [!!] $m" -ForegroundColor Yellow }
function Write-Info($m)  { Write-Host "    [..] $m" -ForegroundColor Gray }
function Write-Fail($m)  { Write-Host "    [FAIL] $m" -ForegroundColor Red }

# ===========================================================================
# 模式 A：从备份恢复
# ===========================================================================
$helper = Join-Path $ScriptDir 'install_receipt.py'

# 仅在路径确实缺失时返回假，断链或访问失败都必须停止。
function Test-ReceiptFile([string]$path) {
    $ErrorActionPreference = 'Stop'
    try {
        $attributes = [IO.File]::GetAttributes($path)
    } catch [IO.FileNotFoundException], [IO.DirectoryNotFoundException] {
        return $false
    }
    if ($attributes -band ([IO.FileAttributes]::ReparsePoint -bor [IO.FileAttributes]::Directory)) {
        throw "收据或恢复日志必须是普通文件: $path"
    }
    return $true
}

Write-Info "Agent 目录: $AgentDir"
if ($PSBoundParameters.ContainsKey('Restore')) {
    Write-Host "`n╔══════════════════════════════════════════════════════════════╗" -ForegroundColor Magenta
    Write-Host "║   Seep Lab —— 从备份恢复                                   ║" -ForegroundColor Magenta
    Write-Host "╚══════════════════════════════════════════════════════════════╝" -ForegroundColor Magenta

    if (-not (Test-Path -LiteralPath $Restore -PathType Container)) {
        Write-Fail "备份目录不存在: $Restore"
        exit 1
    }
    $ErrorActionPreference = 'Stop'
    if ([IO.File]::GetAttributes($Restore) -band [IO.FileAttributes]::ReparsePoint) {
        Write-Fail "备份目录不能是链接: $Restore"
        exit 1
    }
    if (Test-ReceiptFile (Join-Path $Restore '.seep-recovery.json')) {
        $recoverArgs = @('-IB', $helper, 'recover', '--agent', $AgentDir, '--backup', $Restore)
        if (-not $DryRun) { $recoverArgs += '--apply' }
        & python @recoverArgs
        exit $LASTEXITCODE
    }
    if ([IO.Path]::GetFileName($Restore) -cmatch '^backup-(pi|uninstall|kettu-bot)-[0-9a-f]{12}$') {
        Write-Fail '新格式备份缺少 .seep-recovery.json，已停止恢复'
        exit 1
    }
    Write-Step "1/2  扫描备份内容"
    $items = @(Get-ChildItem -LiteralPath $Restore -Recurse -Force -ErrorAction Stop)
    Write-Info "备份目录: $Restore"
    Write-Info "条目数: $($items.Count)"

    Write-Step "2/2  恢复"
    if ($DryRun) {
        foreach ($i in $items) { Write-Info "将恢复: $($i.FullName.Substring($Restore.Length + 1))" }
        Write-Warn2 '-DryRun 模式，未做任何修改'
        exit 0
    }
    $restored = 0
    foreach ($i in $items) {
        $rel = $i.FullName.Substring($Restore.Length + 1)
        $dst = Join-Path $AgentDir $rel
        if ($i.PSIsContainer) {
            [IO.Directory]::CreateDirectory($dst) | Out-Null
        } else {
            [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($dst)) | Out-Null
            Copy-Item -LiteralPath $i.FullName -Destination $dst -Force -ErrorAction Stop
            $restored++
        }
    }
    Write-Ok "已恢复 $restored 个文件"
    Write-Info "请完全重启 Agent 会话后生效"
    exit 0
}

# ===========================================================================
# 模式 B：卸载
# ===========================================================================
Write-Host "`n╔══════════════════════════════════════════════════════════════╗" -ForegroundColor Magenta
Write-Host "║   Seep 逆向工程工作台 —— 一键卸载                             ║" -ForegroundColor Magenta
Write-Host "╚══════════════════════════════════════════════════════════════╝" -ForegroundColor Magenta
if ($DryRun) { Write-Warn2 'DRY-RUN 模式：只预览，不做任何修改' }

function Confirm-Uninstall([int]$totalToRemove) {
    if ($totalToRemove -eq 0) {
        Write-Host "`n[√] 没有符合移除条件的项目。" -ForegroundColor Green
        exit 0
    }

    if ($DryRun) {
        Write-Host "`n[DRY-RUN] 以上 $totalToRemove 项将被移除，未做任何修改。" -ForegroundColor Yellow
        Write-Info '去掉 -DryRun 参数即可真正执行'
        exit 0
    }

    if (-not $Yes) {
        Write-Host "`n即将移除以上 $totalToRemove 项。你的数据（模型凭据 / 自定义配置）不会被触碰。" -ForegroundColor Yellow
        $ans = Read-Host '确认卸载？输入 yes 继续'
        if ($ans -notin @('yes', 'y', 'Y', 'YES')) { Write-Info '已取消'; exit 0 }
    }
}

if (Test-ReceiptFile (Join-Path $AgentDir '.seep-install-receipt.json')) {
    $ErrorActionPreference = 'Stop'
    $receiptArgs = @('-IB', $helper, 'remove', '--agent', $AgentDir)
    if ($KeepSkills) { $receiptArgs += '--keep-skills' }
    if ($KeepPrompts) { $receiptArgs += '--keep-prompts' }
    if ($KeepMcp) { $receiptArgs += '--keep-mcp' }
    if ($KeepPackages) { $receiptArgs += '--keep-packages' }

    Write-Step '按安装收据预览将要移除的内容'
    $preview = @(& python @receiptArgs)
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    foreach ($item in $preview) { Write-Info $item }
    Confirm-Uninstall $preview.Count
    & python @receiptArgs --apply
    exit $LASTEXITCODE
}

Write-Info '无安装收据，无法确认归属，保留所有文件、配置和备份。'
exit 0
