#Requires -Version 5.1
<#
  让 x64dbg 在登录时自动启动（它的 MCP 插件随调试器一起起服务）。
  这样手机远程控制 Kettu 时，不需要有人去点调试器图标 —— 会话一开就能连上 9094。

  用法：
    powershell -File setup\x64dbg-autostart.ps1 -Action register
    powershell -File setup\x64dbg-autostart.ps1 -Action status
    powershell -File setup\x64dbg-autostart.ps1 -Action remove
#>
param(
    [ValidateSet('register', 'remove', 'status')]$Action = 'status',
    [string]$Python = '',
    [string]$Repo = ''
)

$ErrorActionPreference = 'Stop'
$TaskName = 'Seep-x64dbg-mcp'

if ([string]::IsNullOrWhiteSpace($Repo)) {
    $Repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
}
$Launcher = Join-Path $Repo 'Tool\scripts\x64dbg_start.py'
if (-not (Test-Path -LiteralPath $Launcher)) { throw "找不到启动脚本：$Launcher" }

if ([string]::IsNullOrWhiteSpace($Python)) {
    $cmd = Get-Command python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { $Python = $cmd.Source }
    if ([string]::IsNullOrWhiteSpace($Python)) { throw '未找到 python，请用 -Python 指定' }
}
$Python = (Resolve-Path -LiteralPath $Python).Path

switch ($Action) {
    'status' {
        $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if ($task) {
            Write-Host "[OK] 已注册计划任务：$TaskName（登录时启动 x64dbg）"
            $task.Triggers | ForEach-Object { Write-Host "   trigger: $($_.CimClass.CimClassName)" }
        } else {
            Write-Host "[--] 未注册（x64dbg 需要手动启动，或按需运行 Tool\scripts\x64dbg_start.py）"
        }
    }
    'register' {
        $argLine = [string]('"' + $Launcher + '"')
        $taskAction = New-ScheduledTaskAction -Execute $Python -Argument $argLine -WorkingDirectory $Repo
        $trigger = New-ScheduledTaskTrigger -AtLogOn
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -Hidden
        Register-ScheduledTask -TaskName $TaskName -Action $taskAction -Trigger $trigger -Settings $settings -Force | Out-Null
        Write-Host "[OK] 已注册计划任务：$TaskName（登录时启动 x64dbg 与 MCP 服务）"
    }
    'remove' {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
        Write-Host "[OK] 已移除计划任务：$TaskName"
    }
}
