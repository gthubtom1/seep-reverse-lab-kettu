#Requires -Version 5.1
<#
  Seep Lab —— IDA Pro 探测与配置 (加强版)
  解决：
    1. 支持交互式输入/参数传参/全盘智能多点探测自定义路径（解决写死 D:\Tool\IDA Pro 问题）
    2. 支持 IDA 9.x 原生 idalib_supervisor 模式及传统 server.py 模式
    3. 写入 JSON 时严格转义反斜杠与使用 UTF-8 No BOM，杜绝 Node.js JSON.parse 崩溃
    4. 增量合并 mcp.json，杜绝覆盖用户已有的其他 MCP 配置（如 x64dbg）
#>
[CmdletBinding()]
param(
    [string]$IdaRoot = '',
    [switch]$SkipPip,
    [switch]$Interactive
)

$ErrorActionPreference = 'Continue'
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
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

Write-Host "`n  === IDA Pro 智能探测与配置 ===" -ForegroundColor Cyan

# ---------------------------------------------------------------- 1. 探测
$found = $null

if ($IdaRoot -ne '' -and (Test-Path (Join-Path $IdaRoot 'ida.exe'))) {
    $found = (Resolve-Path $IdaRoot).Path
}

# 环境变量次优先 —— 装在任何地方的用户只需设一次 SEEP_IDA_ROOT，
# 之后 install / verify / resolve-tools 都能找到，不用每次传参。
if (-not $found -and -not [string]::IsNullOrWhiteSpace($env:SEEP_IDA_ROOT)) {
    $envRoot = $env:SEEP_IDA_ROOT.Trim().Trim('"').Trim("'")
    if (Test-Path (Join-Path $envRoot 'ida.exe')) {
        $found = (Resolve-Path $envRoot).Path
        Write-Info ("从 SEEP_IDA_ROOT 找到: {0}" -f $found)
    }
    elseif (Test-Path $envRoot) {
        # 允许指向 ida.exe 本身或它的父目录
        $parent = Split-Path -Parent $envRoot
        if (Test-Path (Join-Path $parent 'ida.exe')) { $found = (Resolve-Path $parent).Path }
    }
}

if (-not $found) {
    # 常用候选路径列表（覆盖 C/D/E/F 盘常见安装目录、桌面、Program Files）
    $candidates = @(
        'D:\Tool\IDA Pro',
        'C:\Program Files\IDA Pro',
        'C:\Program Files\IDA Professional 9.0',
        'C:\Program Files\IDA Pro 9.4',
        'C:\Program Files\IDA Professional 9.4',
        'C:\Program Files\IDA Free',
        'C:\IDA Pro',
        'C:\IDA',
        'D:\IDA Pro',
        'D:\IDA',
        'E:\IDA Pro',
        'F:\IDA Pro',
        (Join-Path $env:USERPROFILE 'Desktop\IDA Pro\App\IDA Pro'),
        (Join-Path $env:USERPROFILE 'Desktop\IDA Pro 9.4\App\IDA Pro'),
        (Join-Path $env:USERPROFILE 'Tools\IDA Pro 9.4\App\IDA Pro')
    )

    foreach ($c in $candidates) {
        if (Test-Path (Join-Path $c 'ida.exe')) {
            $found = (Resolve-Path $c).Path
            break
        }
    }
}

# 注册表与快捷方式探测
if (-not $found) {
    $regPaths = @(
        'HKCU:\Software\Hex-Rays\IDA Pro',
        'HKLM:\SOFTWARE\Hex-Rays\IDA Pro',
        'HKCU:\Software\Hex-Rays\IDA',
        'HKLM:\SOFTWARE\Hex-Rays\IDA'
    )
    foreach ($rp in $regPaths) {
        if (Test-Path $rp) {
            $prop = (Get-ItemProperty $rp -ErrorAction SilentlyContinue).InstallDir
            if ($prop -and (Test-Path (Join-Path $prop 'ida.exe'))) {
                $found = (Resolve-Path $prop).Path
                break
            }
        }
    }
}

# 若仍未找到且允许交互，则提示用户输入
if (-not $found -and ($Interactive -or [Environment]::UserInteractive)) {
    Write-Host "`n    [?] 未在默认路径检测到 IDA Pro。" -ForegroundColor Yellow
    $userInput = Read-Host "    请输入您的 IDA Pro 完整安装目录 (直接回车跳过)"
    if ($userInput -and $userInput.Trim() -ne '') {
        $uPath = $userInput.Trim().Trim('"').Trim("'")
        if (Test-Path (Join-Path $uPath 'ida.exe')) {
            $found = (Resolve-Path $uPath).Path
        } elseif (Test-Path $uPath) {
            $found = (Resolve-Path $uPath).Path
        }
    }
}

if (-not $found) {
    Write-Warn '未检测到 IDA Pro 安装路径'
    Write-Host @'

    说明：IDA Pro 为商业软件，本工作台不随包分发。
    · 若无需 IDA Pro，工作台已默认启用内置 Radare2 无头分析套件承接，核心链路 100% 可用。
    · 若已安装但路径特殊，可随时运行以下命令绑定：
        powershell -ExecutionPolicy Bypass -File .\setup\install-ida.ps1 -IdaRoot "F:\你的\IDA路径"
'@ -ForegroundColor Gray
    exit 0
}

Write-Ok "已成功定位 IDA Pro: $found"

# 若不在默认位置，建议把它固化到环境变量，否则下次 verify / resolve-tools
# 还是得重新扫一遍候选表，而且别的脚本可能认不出来。
$defaultRoots = @('D:\Tool\IDA Pro', 'C:\Program Files\IDA Pro', 'C:\Program Files\IDA Professional 9.0', 'C:\IDA Pro')
$isDefault = $false
foreach ($dr in $defaultRoots) { if ($found -eq $dr) { $isDefault = $true; break } }
if (-not $isDefault -and $env:SEEP_IDA_ROOT -ne $found) {
    Write-Info "IDA 不在默认位置。建议固化到环境变量，以后所有脚本都能直接找到："
    Write-Info "    [Environment]::SetEnvironmentVariable('SEEP_IDA_ROOT','$found','User')"
}

# ---------------------------------------------------------------- 2. 定位 Python
$idaPy = $null
$pyCandidates = @(
    (Join-Path $found 'python311\python.exe'),
    (Join-Path $found 'python3\python.exe'),
    (Join-Path $found 'python\python.exe'),
    (Join-Path $found 'plugins\idapython3\python.exe')
)

foreach ($p in $pyCandidates) {
    if (Test-Path $p) { $idaPy = (Resolve-Path $p).Path; break }
}

if (-not $idaPy) {
    $g = Get-Command python -ErrorAction SilentlyContinue
    if ($g) { $idaPy = $g.Source; Write-Warn "IDA 内置 Python 未找到，改用系统全局 Python: $idaPy" }
}

if ($idaPy) {
    Write-Ok "IDA Python 解释器: $idaPy"
} else {
    Write-Warn '未找到可用的 Python 解释器，IDA MCP 连通性可能受限'
}

# ---------------------------------------------------------------- 3. 装配 ida-pro-mcp
if (-not $SkipPip -and $idaPy) {
    Write-Info '正在为 IDA Python 检查与安装 ida-pro-mcp 依赖...'
    & $idaPy -m pip install --quiet --upgrade ida-pro-mcp 2>&1 | Out-Null
    if ($LASTEXITCODE -eq 0) {
        Write-Ok 'ida-pro-mcp 已就绪'
    } else {
        Write-Warn 'ida-pro-mcp 自动 pip 安装失败（可手动执行: & $idaPy -m pip install ida-pro-mcp）'
    }
}

# ---------------------------------------------------------------- 4. 解析 IDA MCP 服务端入口
# 优先策略：
# A. IDA 9.x 原生 supervisor 模块模式 (支持 -m ida_pro_mcp.idalib_supervisor --stdio)
# B. 传统 server.py 脚本模式 (自动递归寻找包含 ida_pro_mcp\server.py 的真实目录)
$serverArgs = @()
$serverScript = $null

$spCandidates = @(
    (Join-Path $found 'python311\Lib\site-packages\ida_pro_mcp\server.py'),
    (Join-Path $found 'python3\Lib\site-packages\ida_pro_mcp\server.py'),
    (Join-Path $found 'Lib\site-packages\ida_pro_mcp\server.py'),
    (Join-Path $found 'plugins\ida_pro_mcp\server.py')
)

foreach ($sp in $spCandidates) {
    if (Test-Path $sp) {
        $serverScript = (Resolve-Path $sp).Path
        break
    }
}

if ($serverScript) {
    # 转换为正斜杠，防止 JSON 转义崩溃
    $serverScriptNorm = $serverScript.Replace('\', '/')
    $serverArgs = @($serverScriptNorm)
    Write-Ok "定位到 IDA Server 脚本: $serverScript"
} else {
    # 采用模块方式拉起
    $serverArgs = @("-m", "ida_pro_mcp.idalib_supervisor", "--stdio")
    Write-Ok "配置为 IDA 原生模块运行模式 (-m ida_pro_mcp.idalib_supervisor)"
}

# ---------------------------------------------------------------- 5. 只传递可选服务默认值，原件由合并器和收据批次处理
function Write-OptionalConfig {
    # 上级使用 2>&1 时，PowerShell 5.1 会将 stderr 诊断视为错误。按退出码和 stdout 判定。
    $OutputEncoding = [Text.UTF8Encoding]::new($false)
    $configPython = if ($env:SEEP_PYTHON) { $env:SEEP_PYTHON } else { 'python' }
    $merge = Join-Path $ScriptDir 'mcp-merge.py'
    $receipt = Join-Path $ScriptDir 'install_receipt.py'
    $idaPyNorm = if ($idaPy) { $idaPy.Replace('\', '/') } else { "python" }

    $idaEntry = [PSCustomObject]@{
        command = $idaPyNorm
        args    = $serverArgs
        env     = [PSCustomObject]@{
            PYTHONIOENCODING = "utf-8"
        }
        transport = "stdio"
        lifecycle = "eager"
        requestTimeoutMs = 180000
    }

    $defaults = @{ mcpServers = @{ ida = $idaEntry } }
    $json = ConvertTo-Json -InputObject $defaults -Depth 6 -Compress -ErrorAction Stop
    $result = $json | & $configPython -IB -X utf8 $merge protect-pi $AgentDir
    if ($LASTEXITCODE -ne 0 -or $result -isnot [string] -or $result -cne 'OK') {
        throw 'mcp.json 配置预检失败，请核对现有配置。'
    }
    $result = $json | & $configPython -IB -X utf8 $receipt config --agent $AgentDir
    if ($LASTEXITCODE -ne 0 -or $result -isnot [string] -or $result -cne 'OK') {
        throw 'mcp.json 配置批次失败，请检查配置与安装收据。'
    }
}

Write-OptionalConfig
Write-Ok 'mcp.json 已完成配置合并检查'
