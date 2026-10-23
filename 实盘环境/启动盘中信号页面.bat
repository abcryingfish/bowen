@echo off
chcp 65001 >nul
cd /d "%~dp0.."
set PYTHONIOENCODING=utf-8
call "可视化\resolve_lan_ip.bat"
".venv\Scripts\python.exe" -u "可视化\web_server.py" --port %WEB_PORT% --open-browser
if errorlevel 1 pause
