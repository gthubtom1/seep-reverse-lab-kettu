#Requires -Version 5.1
# 校验离线 ZIP 与已有文件，缺失时只补齐缺项。调用方检查 $LASTEXITCODE。
[CmdletBinding()]
param([string]$Python = '')

$ErrorActionPreference = 'Stop'
try {
    if (-not $Python) {
        $agent = if ($env:SEEP_AGENT_DIR) { $env:SEEP_AGENT_DIR }
                 elseif ($env:PI_CODING_AGENT_DIR) { $env:PI_CODING_AGENT_DIR }
                 else { Join-Path $env:USERPROFILE '.pi\agent' }
        $onPath = Get-Command python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        foreach ($candidate in @($env:SEEP_PYTHON, (Join-Path $agent 'seep-venv\Scripts\python.exe'),
                                (Join-Path $agent 'seep-venv/bin/python'), $onPath.Source)) {
            if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
                $Python = $candidate
                break
            }
        }
    }
    if (-not $Python) { throw '离线文件校验需要 Python 3.11+，请设置 SEEP_PYTHON。' }
    $helper = Join-Path $PSScriptRoot 'dependency_integrity.py'
    $result = & $Python -I -B $helper
    if ($LASTEXITCODE -ne 0 -or $result -isnot [string] -or $result -cnotmatch '^OK ([0-9]+)$') {
        throw "离线文件校验失败，返回码 $LASTEXITCODE。"
    }
    if ($Matches[1] -eq '0') {
        Write-Host '  [SKIP] 离线依赖已逐项校验，跳过解压。' -ForegroundColor Green
    } else {
        Write-Host "  [OK] 离线依赖校验通过，补齐 $($Matches[1]) 个文件。" -ForegroundColor Green
    }
    exit 0
} catch {
    Write-Host "  [FAIL] $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
