@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion
cd /d "%~dp0"
if not exist "BeaverWorkshop\runtime\python.exe" (
 echo 缺少随包运行环境。请保留原资料，重新完整解压安装包。
 pause
 exit /b 1
)
"BeaverWorkshop\runtime\python.exe" -IB -X utf8 "diagnose.py" --ask
if errorlevel 2 echo 运行环境未能完成检查。请保留系统提示并核对安装包。
pause
