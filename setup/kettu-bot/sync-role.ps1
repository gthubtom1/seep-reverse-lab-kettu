#Requires -Version 5.1
<#
  把仓库内的 Bot 角色写进 Kettu 的 Bot（只改标记块，保留标记外的用户内容）。

  为什么单独一个脚本：安装器的 Pi/共享层走的是"暂存 + 收据"流程（stage -> install_receipt.py），
  Kettu 的 bots 目录不在那套收据范围内，混进去会破坏"只写本次登记路径"的约束。
  所以角色同步单独执行、单独备份、可反复运行。

  用法：
    powershell -NoProfile -ExecutionPolicy Bypass -File ./setup/kettu-bot/sync-role.ps1
    powershell ... -BotHandle seep-orig -Role setup/kettu-bot/bot-role.md -DryRun
#>
[CmdletBinding()]
param(
    [string]$BotHandle = 'seep-orig',
    [string]$Role = '',
    [string]$BotsRoot = '',
    [switch]$DryRun,
    [switch]$PrintRole
)

$ErrorActionPreference = 'Stop'
function Write-Ok([string]$m) { Write-Host "    [OK] $m" -ForegroundColor Green }
function Write-Warn([string]$m) { Write-Host "    [!!] $m" -ForegroundColor Yellow }
function Write-Info([string]$m) { Write-Host "    [..] $m" -ForegroundColor DarkGray }

$Repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
if ([string]::IsNullOrWhiteSpace($Role)) { $Role = Join-Path $PSScriptRoot 'bot-role.md' }
if (-not (Test-Path -LiteralPath $Role -PathType Leaf)) { throw "找不到角色文件：$Role" }
$Role = (Resolve-Path -LiteralPath $Role).Path

if ([string]::IsNullOrWhiteSpace($BotsRoot)) {
    $appData = if ($env:APPDATA) { $env:APPDATA } else { throw 'APPDATA 不可用，请用 -BotsRoot 指定 Kettu bots 目录' }
    $BotsRoot = Join-Path $appData 'Kettu\bots'
}
if (-not (Test-Path -LiteralPath $BotsRoot -PathType Container)) {
    throw "Kettu bots 目录不存在：$BotsRoot（先在本机创建 Bot，或确认 -BotsRoot）"
}

$BEGIN = '<!-- seep:begin -->'
$END = '<!-- seep:end -->'

if ($PrintRole) {
    # 没有 Kettu 权限或不想脚本改文件时，直接输出角色正文，粘贴到 Bot 的角色框即可。
    [Console]::Out.Write([IO.File]::ReadAllText($Role, [Text.Encoding]::UTF8))
    exit 0
}

Write-Host "`n>>> 同步 Bot 角色：$BotHandle" -ForegroundColor Cyan

$targets = @()
$seen = @()
foreach ($dir in (Get-ChildItem -LiteralPath $BotsRoot -Directory | Sort-Object Name)) {
    $meta = Join-Path $dir.FullName 'bot.json'
    if (-not (Test-Path -LiteralPath $meta -PathType Leaf)) { continue }
    try { $json = [IO.File]::ReadAllText($meta, [Text.Encoding]::UTF8) | ConvertFrom-Json } catch { continue }
    $handle = if ($json.handle) { [string]$json.handle } elseif ($json.id) { [string]$json.id } else { '' }
    if ($handle) { $seen += ($handle.TrimStart('@') + '  (' + [string]$json.id + ')') }
    if ($handle.TrimStart('@') -ne $BotHandle.TrimStart('@')) { continue }
    $targets += [PSCustomObject]@{ Dir = $dir.FullName; Handle = $handle; Id = [string]$json.id }
}
if (-not $targets.Count) {
    Write-Warn "没有 handle 为 $BotHandle 的 Bot，本次未写入任何文件。"
    if ($seen.Count) {
        Write-Info ("本机已有 Bot：" + ($seen -join '；'))
    } else {
        Write-Info '本机 Bots 目录下没有可用 Bot。'
    }
    Write-Host ''
    Write-Info '手动创建路线（不需要脚本权限）：'
    Write-Host '  1) 打开 Kettu → Bots → 新建 Bot（名称、头像随意）'
    Write-Host "  2) handle 填 $BotHandle（或任意名字，之后用 -BotHandle 指向它）"
    Write-Host '  3) 保存后任选其一：'
    Write-Host '     · 重跑本脚本，自动写入 ROLE.md 标记块'
    Write-Host '     · 或运行 -PrintRole，把输出整段粘贴到 Bot 的角色说明框'
    exit 2
}

$body = ([IO.File]::ReadAllText($Role, [Text.Encoding]::UTF8)).TrimEnd()
foreach ($t in $targets) {
    $path = Join-Path $t.Dir 'ROLE.md'
    $existing = ''
    if (Test-Path -LiteralPath $path -PathType Leaf) {
        $existing = [IO.File]::ReadAllText($path, [Text.Encoding]::UTF8)
    }
    # 有标记时只替换标记块，保留标记外的用户内容；没有标记时整份替换（角色文件由本脚本托管），
    # 首次替换前一律备份原文件。
    $head = $existing
    $tail = ''
    if ($existing -match [regex]::Escape($BEGIN)) {
        $before = $existing.Substring(0, $existing.IndexOf($BEGIN))
        $afterIndex = $existing.IndexOf($END)
        $after = if ($afterIndex -ge 0) { $existing.Substring($afterIndex + $END.Length) } else { '' }
        $head = $before.TrimEnd()
        $tail = $after.TrimEnd()
    } else {
        $head = ''
    }
    $pieces = @()
    if ($head) { $pieces += $head }
    $pieces += $BEGIN
    $pieces += $body
    $pieces += $END
    if ($tail) { $pieces += $tail }
    $content = ($pieces -join "`n`n") + "`n"

    if ($content -eq $existing) {
        Write-Ok "$($t.Handle)（$($t.Id)）角色已是当前版本，未重写"
        continue
    }
    if ($DryRun) {
        Write-Info "[DryRun] 将写入 $path（$($content.Length) 字符）"
        continue
    }
    if ($existing) {
        $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
        $backup = Join-Path $t.Dir ("ROLE.md.bak-" + $stamp)
        [IO.File]::WriteAllText($backup, $existing, (New-Object Text.UTF8Encoding $false))
        Write-Info "已备份原角色：$backup"
    }
    [IO.File]::WriteAllText($path, $content, (New-Object Text.UTF8Encoding $false))
    Write-Ok "$($t.Handle)（$($t.Id)）角色已写入：$path"
}

Write-Host "`n提示：Kettu 在 Bot 详情里展示 ROLE.md；正在运行的 Bot 会话需要新开才会读到新角色。" -ForegroundColor DarkGray
