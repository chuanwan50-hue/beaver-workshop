@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion
cd /d "%~dp0"
"BeaverWorkshop\runtime\python.exe" -IB -X utf8 "setup_wizard.py" %*
if errorlevel 1 (pause & exit /b 1)
exit /b 0
