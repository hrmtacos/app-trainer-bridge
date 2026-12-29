#!/bin/bash
cd "$(dirname "$0")"
[ -x .venv-mac/bin/python ] || bash mac-setup.command || exit 1
# caffeinate keeps the Mac and display awake for the ride (screen capture
# stops if the display sleeps), and lets them sleep again when this exits.
exec caffeinate -dims ./.venv-mac/bin/python trainer_bridge.py run "$@"
