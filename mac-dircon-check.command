#!/bin/bash
cd "$(dirname "$0")"
[ -x .venv-mac/bin/python ] || bash mac-setup.command || exit 1
./.venv-mac/bin/python trainer_bridge.py dircon-check "$@"
