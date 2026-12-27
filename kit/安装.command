#!/bin/bash
set -eu
cd "$(dirname "$0")"
exec ./河狸工坊.app/Contents/Resources/runtime/bin/python3.12 -IB -X utf8 ./setup_wizard.py "$@"
