<#
.SYNOPSIS
    Windows 本地一键启动 Stock 后端服务（免 Docker）。

.DESCRIPTION
    在当前仓库内以后台方式启动 FastAPI 服务（main.py --serve-only），并等待 /health 返回
    {"status":"ok"} 后输出访问地址。脚本兼容 Windows PowerShell 5.1。

    - 幂等：若目标端口上的服务已经健康运行，则提示「服务已在运行」，不会重复拉起进程。
    - 端口被非 Stock 服务占用时明确报错退出，避免误判。
    - 默认复用已构建的前端产物（static/index.html），设置 WEBUI_AUTO_BUILD=false 快速复启；
      产物缺失或显式传入 -RebuildWeb 时允许后端在启动阶段构建前端。

.PARAMETER BindHost
    监听地址，默认 127.0.0.1。

.PARAMETER Port
    监听端口，默认 8000。

.PARAMETER NoBrowser
    启动后不自动打开浏览器。

.PARAMETER RebuildWeb
    强制允许启动阶段重建前端（忽略已存在的 static/index.html）。

.PARAMETER HealthTimeoutSeconds
    等待 /health 就绪的超时秒数，默认 30。需要构建前端时会自动延长等待时间。

.PARAMETER StartupGraceSeconds
    主超时到期但进程仍存活时的额外宽限秒数，默认 90。用于慢机器上后端导入较慢的情况，
    宽限期内仍未就绪则报错并清理进程。

.EXAMPLE
    .\scripts\start-stock-windows.ps1

.EXAMPLE
    .\scripts\start-stock-windows.ps1 -Port 18000 -NoBrowser
#>
[CmdletBinding()]
param(
    [string]$BindHost = '127.0.0.1',
    [int]$Port = 8000,
    [switch]$NoBrowser,
    [switch]$RebuildWeb,
    [int]$HealthTimeoutSeconds = 30,
    [int]$StartupGraceSeconds = 90
)

$ErrorActionPreference = 'Stop'

# ---------------------------------------------------------------- 路径与常量
$script:ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$script:PythonExe = Join-Path $script:ProjectRoot '.venv\Scripts\python.exe'
$script:AppEntry = Join-Path $script:ProjectRoot 'main.py'
$script:WebIndex = Join-Path $script:ProjectRoot 'static\index.html'
$script:LogDir = Join-Path $script:ProjectRoot 'logs'

if ($Port -lt 1 -or $Port -gt 65535) {
    Write-Host "[Stock] 端口号无效：$Port（应为 1-65535）。" -ForegroundColor Red
    exit 1
}

if ($Port -eq 8000) {
    $script:OutLog = Join-Path $script:LogDir 'stock-server.out.log'
    $script:ErrLog = Join-Path $script:LogDir 'stock-server.err.log'
    $script:PidFile = Join-Path $script:LogDir 'stock-server.pid'
} else {
    $script:OutLog = Join-Path $script:LogDir "stock-server-$Port.out.log"
    $script:ErrLog = Join-Path $script:LogDir "stock-server-$Port.err.log"
    $script:PidFile = Join-Path $script:LogDir "stock-server-$Port.pid"
}

# 0.0.0.0 / :: 只用于监听，探测与浏览器访问统一走 127.0.0.1
$script:ProbeHost = $BindHost
if ($BindHost -in @('0.0.0.0', '::', '*', '')) {
    $script:ProbeHost = '127.0.0.1'
}
$script:BaseUrl = "http://$($script:ProbeHost):$Port"
$script:HealthUrl = "$($script:BaseUrl)/health"
$script:TodayUrl = "$($script:BaseUrl)/today"

# ---------------------------------------------------------------- 辅助函数
function Write-Step { param([string]$Message) Write-Host "[Stock] $Message" -ForegroundColor Cyan }
function Write-Ok { param([string]$Message) Write-Host "[Stock] $Message" -ForegroundColor Green }
function Write-Warn { param([string]$Message) Write-Host "[Stock] $Message" -ForegroundColor Yellow }
function Write-Err { param([string]$Message) Write-Host "[Stock] $Message" -ForegroundColor Red }

function Get-ListeningPid {
    <# 返回指定端口的监听进程 PID，未被监听时返回 0。 #>
    param([int]$TargetPort)

    try {
        $conn = Get-NetTCPConnection -LocalPort $TargetPort -State Listen -ErrorAction Stop |
            Select-Object -First 1
        if ($conn) { return [int]$conn.OwningProcess }
    } catch {
        # 权限或系统不支持时回退到 netstat
    }

    $lines = & netstat.exe -ano -p TCP 2>$null
    foreach ($line in $lines) {
        if ($line -match '^\s*TCP\s+\S+:(\d+)\s+\S+\s+LISTENING\s+(\d+)\s*$') {
            if ([int]$Matches[1] -eq $TargetPort) { return [int]$Matches[2] }
        }
    }
    return 0
}

function Test-StockHealth {
    <# 探测 /health 是否返回 {"status":"ok"}。 #>
    param([string]$Url)

    try {
        $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 5 -ErrorAction Stop
        if ($response.StatusCode -ne 200) { return $false }
        $payload = $response.Content | ConvertFrom-Json
        return ($payload.status -eq 'ok')
    } catch {
        return $false
    }
}

function Get-ProcessCommandLine {
    param([int]$ProcessId)
    try {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction Stop
        if ($proc -and $proc.CommandLine) { return [string]$proc.CommandLine }
    } catch {
        # 取不到命令行时按空处理，由调用方决定是否终止操作
    }
    return ''
}

function Show-LogTail {
    param([string]$Path, [int]$Lines = 30)
    if (-not (Test-Path $Path)) { return }
    $content = Get-Content -Path $Path -Tail $Lines -ErrorAction SilentlyContinue
    if ($content) {
        Write-Host "----- 最近日志：$Path -----" -ForegroundColor DarkGray
        $content | ForEach-Object { Write-Host $_ -ForegroundColor DarkGray }
        Write-Host "--------------------------" -ForegroundColor DarkGray
    }
}

# ---------------------------------------------------------------- 前置校验
if (-not (Test-Path $script:PythonExe)) {
    Write-Err "未找到虚拟环境解释器：$($script:PythonExe)"
    Write-Err "请先在项目根目录创建虚拟环境并安装依赖："
    Write-Err "    python -m venv .venv"
    Write-Err "    .\.venv\Scripts\python.exe -m pip install -r requirements.txt"
    exit 1
}
if (-not (Test-Path $script:AppEntry)) {
    Write-Err "未找到后端入口文件：$($script:AppEntry)"
    exit 1
}
if (-not (Test-Path $script:LogDir)) {
    New-Item -ItemType Directory -Path $script:LogDir -Force | Out-Null
}

# ---------------------------------------------------------------- 幂等检测
if (Test-StockHealth $script:HealthUrl) {
    Write-Ok "服务已在运行：$($script:BaseUrl)（未重复拉起进程）"
    if (-not $NoBrowser) {
        try { Start-Process $script:TodayUrl | Out-Null } catch { Write-Warn '自动打开浏览器失败，请手动访问上面的地址。' }
    }
    exit 0
}

$existingPid = Get-ListeningPid -TargetPort $Port
if ($existingPid -ne 0) {
    Write-Err "端口 $Port 已被其他进程占用（PID $existingPid），且不是可用的 Stock 服务。"
    Write-Err "请更换端口后重试，例如：-Port $($Port + 1)"
    exit 1
}

# ---------------------------------------------------------------- 构建策略
$needsBuild = $false
if ($RebuildWeb) {
    $needsBuild = $true
    Write-Step '已指定 -RebuildWeb，启动阶段将重建前端。'
} elseif (Test-Path $script:WebIndex) {
    Write-Step '检测到已构建的前端产物，使用 WEBUI_AUTO_BUILD=false 快速复启。'
} else {
    $needsBuild = $true
    Write-Warn '未找到 static\index.html，启动阶段将构建前端（耗时较长）。'
}

if ($needsBuild) {
    $env:WEBUI_AUTO_BUILD = 'true'
    $effectiveTimeout = [Math]::Max($HealthTimeoutSeconds, 600)
} else {
    $env:WEBUI_AUTO_BUILD = 'false'
    $effectiveTimeout = $HealthTimeoutSeconds
}

# ---------------------------------------------------------------- 后台拉起（脱离父会话/Job Object）
function Test-MonitorEnabledInEnv {
    $envFile = Join-Path $script:ProjectRoot '.env'
    if (-not (Test-Path $envFile)) { return $false }
    foreach ($rawLine in (Get-Content -Path $envFile -ErrorAction SilentlyContinue)) {
        $line = $rawLine.Trim()
        if (-not $line -or $line.StartsWith('#')) { continue }
        if ($line -match '^(STOCK_DESK_MONITOR_ENABLED|AGENT_EVENT_MONITOR_ENABLED)\s*=\s*[''"]?(true|1|yes|on)[''"]?\s*$') {
            return $true
        }
    }
    return $false
}

$useRuntimeScheduler = Test-MonitorEnabledInEnv
if ($useRuntimeScheduler) {
    Write-Step "检测到后台监控已启用，以 uvicorn 模式启动 Stock 服务并拉起后台调度器（$($script:BaseUrl)）..."
    $pyArgsStr = "-m uvicorn api.app:app --host $BindHost --port $Port"
    $pyArgsArr = @('-m', 'uvicorn', 'api.app:app', '--host', $BindHost, '--port', "$Port")
} else {
    Write-Step "正在启动 Stock 服务（$($script:BaseUrl)）..."
    $pyArgsStr = "main.py --serve-only --host $BindHost --port $Port"
    $pyArgsArr = @('main.py', '--serve-only', '--host', $BindHost, '--port', "$Port")
}
$autoBuildVal = if ($needsBuild) { 'true' } else { 'false' }
$launcherPid = 0
$cmdLine = "cmd.exe /c `"set WEBUI_AUTO_BUILD=$autoBuildVal&& `"$($script:PythonExe)`" $pyArgsStr > `"$($script:OutLog)`" 2> `"$($script:ErrLog)`"`""
try {
    $startup = New-CimInstance -ClassName Win32_ProcessStartup -Property @{ ShowWindow = [uint16]0 } -ClientOnly
    $cimResult = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine                = $cmdLine
        CurrentDirectory           = $script:ProjectRoot
        ProcessStartupInformation  = $startup
    } -ErrorAction Stop
    if ($cimResult.ReturnValue -eq 0 -and $cimResult.ProcessId) {
        $launcherPid = [int]$cimResult.ProcessId
    }
} catch {
    $launcherPid = 0
}

if ($launcherPid -eq 0) {
    $fallbackProc = Start-Process -FilePath $script:PythonExe -ArgumentList $pyArgsArr `
        -WorkingDirectory $script:ProjectRoot `
        -RedirectStandardOutput $script:OutLog `
        -RedirectStandardError $script:ErrLog `
        -WindowStyle Hidden `
        -PassThru
    $launcherPid = [int]$fallbackProc.Id
}
Write-Step "启动器进程 PID：$launcherPid"

function Test-LauncherAlive {
    param([int]$PidToCheck)
    return [bool](Get-Process -Id $PidToCheck -ErrorAction SilentlyContinue)
}

# ---------------------------------------------------------------- 等待就绪
$deadline = (Get-Date).AddSeconds($effectiveTimeout)
$healthy = $false
while ((Get-Date) -lt $deadline) {
    if (Test-StockHealth $script:HealthUrl) {
        $healthy = $true
        break
    }
    if (-not (Test-LauncherAlive $launcherPid) -and (Get-ListeningPid -TargetPort $Port) -eq 0) { break }
    Start-Sleep -Milliseconds 500
}

if (-not $healthy) {
    # 进程仍存活时给一段宽限时间，避免慢机器上误判启动失败
    if ((Test-LauncherAlive $launcherPid) -and $StartupGraceSeconds -gt 0) {
        Write-Warn "主超时（$effectiveTimeout 秒）内未就绪，进程仍在运行，再等待 $StartupGraceSeconds 秒..."
        $graceDeadline = (Get-Date).AddSeconds($StartupGraceSeconds)
        while ((Get-Date) -lt $graceDeadline) {
            if (Test-StockHealth $script:HealthUrl) {
                $healthy = $true
                break
            }
            if (-not (Test-LauncherAlive $launcherPid) -and (Get-ListeningPid -TargetPort $Port) -eq 0) { break }
            Start-Sleep -Milliseconds 500
        }
    }
}

if (-not $healthy) {
    Write-Err "服务未就绪（$($script:HealthUrl) 未返回 {\"status\":\"ok\"}）。"
    Show-LogTail -Path $script:ErrLog -Lines 30
    Show-LogTail -Path $script:OutLog -Lines 20
    # 清理本次启动残留的进程，避免占用端口
    $leftover = Get-ListeningPid -TargetPort $Port
    if ($leftover -ne 0) {
        $leftoverCmd = Get-ProcessCommandLine -ProcessId $leftover
        if ($leftoverCmd -match 'main\.py' -and $leftoverCmd -match ("--port[= ]" + $Port + "(\s|$)")) {
            Stop-Process -Id $leftover -Force -ErrorAction SilentlyContinue
        }
    }
    if (Test-LauncherAlive $launcherPid) {
        Stop-Process -Id $launcherPid -Force -ErrorAction SilentlyContinue
    }
    Write-Err '已清理本次启动的进程，请检查日志后重试。'
    exit 1
}

# ---------------------------------------------------------------- 记录 PID
$listenerPid = Get-ListeningPid -TargetPort $Port
if ($listenerPid -eq 0) { $listenerPid = $launcherPid }

$pidInfo = [ordered]@{
    projectRoot = $script:ProjectRoot
    host        = $BindHost
    port        = $Port
    launcherPid = $launcherPid
    listenerPid = $listenerPid
    startedAt   = (Get-Date).ToString('o')
    logOut      = $script:OutLog
    logErr      = $script:ErrLog
}
$pidInfo | ConvertTo-Json | Set-Content -Path $script:PidFile -Encoding UTF8

Write-Ok "服务已启动并通过健康检查（监听 PID $listenerPid）。"
Write-Host ''
Write-Host "  访问地址：$($script:BaseUrl)" -ForegroundColor Green
Write-Host "  今日总览：$($script:TodayUrl)" -ForegroundColor Green
Write-Host "  API 文档：$($script:BaseUrl)/docs" -ForegroundColor Green
Write-Host "  停止服务：.\scripts\stop-stock-windows.ps1 -Port $Port" -ForegroundColor Green
Write-Host "  PID 文件：$($script:PidFile)" -ForegroundColor DarkGray
Write-Host "  运行日志：$($script:OutLog)" -ForegroundColor DarkGray
Write-Host "  错误日志：$($script:ErrLog)" -ForegroundColor DarkGray

if (-not $NoBrowser) {
    try {
        Start-Process $script:TodayUrl | Out-Null
    } catch {
        Write-Warn '自动打开浏览器失败，请手动访问上面的地址。'
    }
}

exit 0
