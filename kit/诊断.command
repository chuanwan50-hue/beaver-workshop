#!/bin/bash
set -u
cd "$(dirname "$0")" || exit 1
if ! /usr/bin/codesign --verify --deep --strict ./河狸工坊.app; then
  echo '程序签名或内容核验失败。请保留资料，在新位置重新完整解压，不要绕过系统保护。'
  exit 1
fi
./河狸工坊.app/Contents/Resources/runtime/bin/python3.12 -IB ./diagnose.py --ask
rc=$?
if [ "$rc" -gt 1 ]; then echo '随包运行环境未能完成检查。请保留系统提示并核对安装包。'; fi
exit "$rc"
