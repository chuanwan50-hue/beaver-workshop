@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion
cd /d "%~dp0"
"BeaverWorkshop\runtime\python.exe" -I -B -X utf8 "install.py" --ask --choose
if errorlevel 1 (pause & exit /b 1)
pause
