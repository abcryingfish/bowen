@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

set TRADE_EXECUTOR=gui
set TRADE_PORT=8093
set TRADE_POLL_SEC=1
set PYTHONIOENCODING=utf-8

echo ============================================================
echo  盘中交易 - GUI 真实交易模式
echo  端口: 8093    执行器: gui (广发易淘金 PC 版)
echo  使用前请确保「广发易淘金PC版」已打开并登录
echo  页面: http://127.0.0.1:8093/
echo ============================================================
echo.

if not defined TRADE_LOG_DIR set "TRADE_LOG_DIR=D:\database\intraday_trade\runtime_logs"
if not exist "%TRADE_LOG_DIR%\." mkdir "%TRADE_LOG_DIR%"
if not exist "%TRADE_LOG_DIR%\." goto log_error
set "TRADE_LOG_STAMP="
for /f %%t in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss_fff"') do set "TRADE_LOG_STAMP=%%t"
if not defined TRADE_LOG_STAMP goto log_error
set "TRADE_LOG_FILE=%TRADE_LOG_DIR%\gui_8093_%TRADE_LOG_STAMP%_%RANDOM%.log"
> "%TRADE_LOG_FILE%" echo [START %date% %time%] executor=gui port=8093
if not exist "%TRADE_LOG_FILE%" goto log_error
echo 运行日志实时写入: %TRADE_LOG_FILE%
echo 请保持此窗口打开；服务退出后会显示退出码。

"%~dp0..\.venv\Scripts\python.exe" -u -X faulthandler "%~dp0..\实盘环境\盘中交易\trade_service.py" >> "%TRADE_LOG_FILE%" 2>&1
set "TRADE_EXIT_CODE=%errorlevel%"
>> "%TRADE_LOG_FILE%" echo [EXIT %date% %time%] exit_code=%TRADE_EXIT_CODE%
echo 服务已结束，退出码: %TRADE_EXIT_CODE%
echo 详细记录: %TRADE_LOG_FILE%

pause
exit /b %TRADE_EXIT_CODE%

:log_error
echo 无法创建运行日志，服务未启动。请检查日志目录: %TRADE_LOG_DIR%
pause
exit /b 1
