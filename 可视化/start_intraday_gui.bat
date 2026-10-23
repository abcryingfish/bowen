@echo off
chcp 65001 >nul
cd /d "%~dp0"

set TRADE_EXECUTOR=gui
set TRADE_PORT=8093
set TRADE_POLL_SEC=1

echo ============================================================
echo  盘中交易 - GUI 真实交易模式
echo  端口: 8093    执行器: gui (广发易淘金 PC 版)
echo  使用前请确保「广发易淘金PC版」已打开并登录
echo  页面: http://127.0.0.1:8093/
echo ============================================================
echo.

"%~dp0..\.venv\Scripts\python.exe" "%~dp0..\实盘环境\盘中交易\trade_service.py"

pause