@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion
cd /d "%~dp0"
echo 只恢复中断的隔离版本切换。请先退出候选，输入原隔离安装目录，直接回车取消。
"BeaverWorkshop\runtime\python.exe" -IB -X utf8 "install.py" --ask --recover
pause
