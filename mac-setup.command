#!/bin/bash
# Trainer Bridge - Mac setup
cd "$(dirname "$0")"

# Prefer a python.org / Homebrew Python 3.10+ (Apple's built-in 3.9 has an old,
# broken Tk that can't show the calibration screen).
PY=""
for c in python3.14 python3.13 python3.12 python3.11 python3.10 \
         /Library/Frameworks/Python.framework/Versions/Current/bin/python3 \
         /opt/homebrew/bin/python3 /usr/local/bin/python3 python3; do
  if command -v "$c" >/dev/null 2>&1; then
    if "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' 2>/dev/null; then
      PY="$c"; break
    fi
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.10 or newer is needed (yours: $(python3 --version 2>&1))."
  echo "Install the latest Python from https://www.python.org/downloads/macos/"
  echo "then run this again."
  exit 1
fi
echo "Using $("$PY" --version) at $(command -v "$PY")"

# Rebuild the environment if it was made with an older Python.
if [ -x .venv-mac/bin/python ] && ! .venv-mac/bin/python -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)'; then
  echo "Replacing old environment (made with $(.venv-mac/bin/python --version))..."
  mv .venv-mac ".venv-mac-old-$(date +%s)"
fi
[ -x .venv-mac/bin/python ] || "$PY" -m venv .venv-mac || { echo "Could not create the virtual environment."; exit 1; }

./.venv-mac/bin/python -m pip install --upgrade pip -q
./.venv-mac/bin/python -m pip install -r requirements-mac.txt || { echo "Install failed. Scroll up for the error."; exit 1; }
./.venv-mac/bin/python -c "import CoreBluetooth, Vision, Quartz, mss, PIL, numpy" || { echo "Installed but failed to load."; exit 1; }
./.venv-mac/bin/python -c "import tkinter; r=tkinter.Tk(); r.destroy()" 2>/dev/null \
  || echo "Warning: the calibration window (tkinter) didn't open. Install Python from python.org."

./.venv-mac/bin/python - <<'PYEOF'
import hashlib, sys, pathlib
req = pathlib.Path("requirements-mac.txt")
(pathlib.Path(sys.prefix) / "trainer_bridge_requirements.sha256").write_text(hashlib.sha256(req.read_bytes()).hexdigest())
PYEOF
echo
echo "Setup complete. Next: bash mac-simulate.command (pairing test) or bash mac-calibrate.command"
