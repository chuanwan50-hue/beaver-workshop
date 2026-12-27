#!/bin/bash
set -eu
cd "$(dirname "$0")"
echo '请退出候选工坊和独立聊天。输入原隔离安装目录，回车使用默认目录。只切换程序，保留原资料。'
IFS= read -r target
./河狸工坊.app/Contents/Resources/runtime/bin/python3.12 -I -B ./install.py "${target:--}" --choose
