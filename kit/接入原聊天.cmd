@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion
cd /d "%~dp0"
"BeaverWorkshop\runtime\python.exe" -IB -X utf8 "client_link.py" %*
if errorlevel 1 (pause & exit /b 1)
if "%~1"=="" pause
exit /b 0
