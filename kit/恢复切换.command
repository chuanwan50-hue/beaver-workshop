#!/bin/bash
set -eu
cd "$(dirname "$0")"
echo '只恢复中断的隔离版本切换。请先退出候选，输入原隔离安装目录，直接回车取消。'
IFS= read -r target
[ -n "$target" ] || exit 0
./河狸工坊.app/Contents/Resources/runtime/bin/python3.12 -IB ./install.py "$target" --recover
