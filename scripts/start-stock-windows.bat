@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0.."

echo [Stock] 正在启动本地服务（免 Docker）...
echo [Stock] 可用参数：-Port 8000 -BindHost 127.0.0.1 -NoBrowser -RebuildWeb
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-stock-windows.ps1" %*
set "EXITCODE=%ERRORLEVEL%"

if not "%EXITCODE%"=="0" (
    echo.
    echo [Stock] 启动失败，退出码 %EXITCODE%。请查看上方错误信息。
    pause
)

endlocal & exit /b %EXITCODE%
