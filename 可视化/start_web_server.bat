@echo off
setlocal EnableDelayedExpansion

chcp 65001 >nul

cd /d "%~dp0"

call "%~dp0resolve_lan_ip.bat"

echo [web] Releasing port %WEB_PORT% if needed...
for /f "usebackq delims=" %%i in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "$port = %WEB_PORT%; $p = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | ForEach-Object { $_.OwningProcess } | Select-Object -Unique); if (-not $p) { $p = @(netstat -ano | Select-String (':' + $port + '\s+.*LISTENING') | ForEach-Object { ($_ -split '\s+')[-1] } | Select-Object -Unique) }; foreach ($id in $p) { if ($id -match '^\d+$') { Write-Output $id } }"`) do (
    echo   stopping PID %%i
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Stop-Process -Id %%i -Force -ErrorAction SilentlyContinue" >nul 2>nul
)

timeout /t 1 /nobreak >nul

echo.
echo [web] Starting web server and intraday proxy. Keep this window open.
echo Local page: http://127.0.0.1:%WEB_PORT%/量化因子/index.html
echo Model validity page: http://127.0.0.1:%WEB_PORT%/模型有效性/index.html
echo Sector rotation page: http://127.0.0.1:%WEB_PORT%/板块轮动/index.html
if defined LAN_IP (
    echo LAN page: http://!LAN_IP!:%WEB_PORT%/量化因子/index.html
    echo LAN model validity page: http://!LAN_IP!:%WEB_PORT%/模型有效性/index.html
    echo LAN sector rotation page: http://!LAN_IP!:%WEB_PORT%/板块轮动/index.html
) else (
    echo LAN page: http://your-ip:%WEB_PORT%/量化因子/index.html
    echo LAN model validity page: http://your-ip:%WEB_PORT%/模型有效性/index.html
    echo LAN sector rotation page: http://your-ip:%WEB_PORT%/板块轮动/index.html
)
echo.

"%~dp0..\.venv\Scripts\python.exe" "%~dp0web_server.py" --port %WEB_PORT% --bind 0.0.0.0

if errorlevel 1 pause
