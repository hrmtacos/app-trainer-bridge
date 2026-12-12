#!/bin/bash
cd "$(dirname "$0")"
[ -x .venv-mac/bin/python ] || bash mac-setup.command || exit 1
./.venv-mac/bin/python mac_ble.py simulate "$@"
