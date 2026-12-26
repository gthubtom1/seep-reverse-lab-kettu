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
    [switch]$CheckCapabilities,
    [string]$IdaRoot = ''
)

$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'setup/update.ps1') @PSBoundParameters
exit $LASTEXITCODE
