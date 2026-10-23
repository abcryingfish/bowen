@echo off
setlocal EnableDelayedExpansion

chcp 65001 >nul

cd /d "%~dp0"

call "%~dp0resolve_lan_ip.bat"

echo [all] Starting API and static web services...

start "market-data-api" cmd /k ""%~dp0start_api_server.bat""
timeout /t 2 /nobreak >nul
start "web-server-8086" cmd /k ""%~dp0start_web_server.bat""
timeout /t 2 /nobreak >nul
REM 模拟模式已停用（只跑 GUI 真实交易）。如需恢复：去掉下面一行的 REM
REM start "intraday-trade-8092" cmd /k ""%~dp0..\.venv\Scripts\python.exe" "%~dp0..\实盘环境\盘中交易\trade_service.py""
timeout /t 1 /nobreak >nul
start "intraday-trade-gui-8093" cmd /k ""%~dp0start_intraday_gui.bat""

echo.
echo Services were started in new windows.
echo Local page: http://127.0.0.1:%WEB_PORT%/量化因子/index.html
echo Intraday trade (GUI real trading): http://127.0.0.1:8093/
if defined LAN_IP (
    echo LAN page: http://!LAN_IP!:%WEB_PORT%/量化因子/index.html
)
echo.
pause
