#!/bin/bash
# Trainer Bridge - Mac setup (Bluetooth sensor part)
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 not found. Install Python from https://www.python.org/downloads/ and run this again."
  exit 1
fi
echo "Using $(python3 --version)"
python3 -m venv .venv-mac || { echo "Could not create the virtual environment."; exit 1; }
./.venv-mac/bin/python -m pip install --upgrade pip
./.venv-mac/bin/python -m pip install -r requirements-mac.txt || { echo "Install failed. Scroll up for the error."; exit 1; }
./.venv-mac/bin/python -c "import CoreBluetooth, Foundation, PyObjCTools" || { echo "Installed but failed to load."; exit 1; }
echo
echo "Setup complete. Next: ./mac-simulate.command"
