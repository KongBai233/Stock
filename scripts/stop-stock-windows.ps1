<#
.SYNOPSIS
    Windows 本地一键停止 Stock 后端服务（免 Docker）。

.DESCRIPTION
    读取启动脚本写入的 PID 文件，校验进程确实属于当前 Stock 仓库后安全停止服务，
    确认端口释放后删除 PID 文件。服务未运行时幂等提示并以 0 退出。
    脚本兼容 Windows PowerShell 5.1。

.PARAMETER Port
    目标端口，默认 8000（与 start-stock-windows.ps1 保持一致）。

.PARAMETER TimeoutSeconds
    等待端口释放的秒数，默认 15。

.EXAMPLE
    .\scripts\stop-stock-windows.ps1

.EXAMPLE
    .\scripts\stop-stock-windows.ps1 -Port 18000
#>
[CmdletBinding()]
param(
    [int]$Port = 8000,
    [int]$TimeoutSeconds = 15
)

$ErrorActionPreference = 'Stop'

# ---------------------------------------------------------------- 路径与常量
$script:ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$script:LogDir = Join-Path $script:ProjectRoot 'logs'

if ($Port -lt 1 -or $Port -gt 65535) {
    Write-Host "[Stock] 端口号无效：$Port（应为 1-65535）。" -ForegroundColor Red
    exit 1
}

if ($Port -eq 8000) {
    $script:PidFile = Join-Path $script:LogDir 'stock-server.pid'
} else {
    $script:PidFile = Join-Path $script:LogDir "stock-server-$Port.pid"
}

# ---------------------------------------------------------------- 辅助函数
function Write-Step { param([string]$Message) Write-Host "[Stock] $Message" -ForegroundColor Cyan }
function Write-Ok { param([string]$Message) Write-Host "[Stock] $Message" -ForegroundColor Green }
function Write-Warn { param([string]$Message) Write-Host "[Stock] $Message" -ForegroundColor Yellow }
function Write-Err { param([string]$Message) Write-Host "[Stock] $Message" -ForegroundColor Red }

function Get-ListeningPid {
    param([int]$TargetPort)

    try {
        $conn = Get-NetTCPConnection -LocalPort $TargetPort -State Listen -ErrorAction Stop |
            Select-Object -First 1
        if ($conn) { return [int]$conn.OwningProcess }
    } catch {
        # 回退到 netstat
    }

    $lines = & netstat.exe -ano -p TCP 2>$null
    foreach ($line in $lines) {
        if ($line -match '^\s*TCP\s+\S+:(\d+)\s+\S+\s+LISTENING\s+(\d+)\s*$') {
            if ([int]$Matches[1] -eq $TargetPort) { return [int]$Matches[2] }
        }
    }
    return 0
}

function Get-ProcessCommandLine {
    param([int]$ProcessId)
    try {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction Stop
        if ($proc -and $proc.CommandLine) { return [string]$proc.CommandLine }
    } catch {
    }
    return ''
}

function Test-IsStockProcess {
    <# 校验命令行是否属于当前仓库的 Stock 服务入口。 #>
    param([string]$CommandLine, [int]$TargetPort)

    if (-not $CommandLine) { return $false }
    if ($CommandLine -notmatch ("--port[= ]" + $TargetPort + "(\s|$)")) { return $false }
    if ($CommandLine -match 'main\.py' -and $CommandLine -match '--serve-only') { return $true }
    if ($CommandLine -match 'uvicorn' -and $CommandLine -match 'api\.app:app') { return $true }
    return $false
}

# ---------------------------------------------------------------- 未运行场景
if (-not (Test-Path $script:PidFile)) {
    $listener = Get-ListeningPid -TargetPort $Port
    if ($listener -eq 0) {
        Write-Ok "服务未运行（端口 $Port 未被监听），无需停止。"
        exit 0
    }
    Write-Warn "端口 $Port 正被 PID $listener 监听，但没有本项目的 PID 文件（$($script:PidFile)），已跳过停止以避免误杀其他进程。"
    exit 0
}

# ---------------------------------------------------------------- 读取 PID 文件
try {
    $raw = Get-Content -Path $script:PidFile -Raw -ErrorAction Stop
    $pidInfo = $raw | ConvertFrom-Json -ErrorAction Stop
} catch {
    Write-Err "PID 文件无法解析：$($script:PidFile)"
    Write-Err $_.Exception.Message
    exit 1
}

$recordedRoot = ''
if ($pidInfo.PSObject.Properties.Name -contains 'projectRoot') { $recordedRoot = [string]$pidInfo.projectRoot }
$recordedPort = 0
if ($pidInfo.PSObject.Properties.Name -contains 'port') { $recordedPort = [int]$pidInfo.port }
$launcherPid = 0
if ($pidInfo.PSObject.Properties.Name -contains 'launcherPid') { $launcherPid = [int]$pidInfo.launcherPid }
$listenerPid = 0
if ($pidInfo.PSObject.Properties.Name -contains 'listenerPid') { $listenerPid = [int]$pidInfo.listenerPid }

if ($recordedRoot -and ($recordedRoot.TrimEnd('\', '/') -ne $script:ProjectRoot.TrimEnd('\', '/'))) {
    Write-Err "PID 文件记录的目录与当前仓库不一致（记录：$recordedRoot，当前：$($script:ProjectRoot)），已放弃停止。"
    exit 1
}
if ($recordedPort -and $recordedPort -ne $Port) {
    Write-Err "PID 文件记录的是端口 $recordedPort，与指定的 $Port 不一致，已放弃停止。"
    exit 1
}

# ---------------------------------------------------------------- 校验并停止
$currentListener = Get-ListeningPid -TargetPort $Port
if ($currentListener -eq 0) {
    Write-Ok "服务未运行（端口 $Port 未被监听），已清理残留 PID 文件。"
    Remove-Item -Path $script:PidFile -Force -ErrorAction SilentlyContinue
    exit 0
}

$stopped = @()
$skipped = @()
$alreadyExited = @()

# 监听进程必须严格校验：命令行属于当前仓库的 Stock 服务才允许停止
$listenerCommandLine = Get-ProcessCommandLine -ProcessId $currentListener
if (-not (Test-IsStockProcess -CommandLine $listenerCommandLine -TargetPort $Port)) {
    Write-Err "端口 $Port 的监听进程 PID $currentListener 不是本仓库的 Stock 服务，已放弃停止以避免误杀。"
    Write-Err "命令行：$listenerCommandLine"
    exit 1
}
try {
    Stop-Process -Id $currentListener -Force -ErrorAction Stop
    $stopped += $currentListener
} catch {
    Write-Warn "停止监听进程 PID $currentListener 失败：$($_.Exception.Message)"
}

# 启动器（父进程）在监听进程结束后可能自行退出，取不到命令行时按已退出处理
if ($launcherPid -gt 0 -and $launcherPid -ne $currentListener) {
    Start-Sleep -Milliseconds 300
    if (Get-Process -Id $launcherPid -ErrorAction SilentlyContinue) {
        $launcherCommandLine = Get-ProcessCommandLine -ProcessId $launcherPid
        if (Test-IsStockProcess -CommandLine $launcherCommandLine -TargetPort $Port) {
            try {
                Stop-Process -Id $launcherPid -Force -ErrorAction Stop
                $stopped += $launcherPid
            } catch {
                Write-Warn "停止启动器进程 PID $launcherPid 失败：$($_.Exception.Message)"
            }
        } else {
            $skipped += $launcherPid
        }
    } else {
        $alreadyExited += $launcherPid
    }
}

foreach ($target in $alreadyExited) {
    Write-Host "  PID $target 已随服务退出，无需处理。" -ForegroundColor DarkGray
}
foreach ($target in $skipped) {
    Write-Warn "已跳过 PID $target（命令行不属于当前仓库的 Stock 服务）。"
}

# ---------------------------------------------------------------- 确认端口释放
$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
$remaining = Get-ListeningPid -TargetPort $Port
while ($remaining -ne 0 -and (Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 500
    $remaining = Get-ListeningPid -TargetPort $Port
}

if ($remaining -ne 0) {
    Write-Err "端口 $Port 仍被 PID $remaining 占用，停止未完全成功，请手动检查。"
    exit 1
}

Remove-Item -Path $script:PidFile -Force -ErrorAction SilentlyContinue
Write-Ok "服务已停止，端口 $Port 已释放。"
if ($stopped.Count -gt 0) {
    Write-Host "  已停止进程：$($stopped -join ', ')" -ForegroundColor DarkGray
}
Write-Host "  已清理 PID 文件：$($script:PidFile)" -ForegroundColor DarkGray
exit 0
