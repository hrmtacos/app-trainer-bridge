#!/bin/bash
# Trainer Bridge - remove what mac-setup installed
cd "$(dirname "$0")"
echo "Trainer Bridge uninstall"
echo
echo "This removes the app's private Python environment (.venv-mac) and the debug folder."
echo "Settings (config.json) and ride logs (logs/) are kept unless you choose to remove them."
echo "Python itself and macOS permissions are not touched (see README)."
read -r -p "Continue? (y/n): " ok
[ "$ok" = "y" ] || exit 0
rm -rf .venv-mac .venv-mac-old-* debug && echo "Removed .venv-mac and debug"
read -r -p "Also delete settings and ride logs? (y/n): " all
if [ "$all" = "y" ]; then rm -rf config.json logs && echo "Removed config.json and logs"; fi
echo
echo "Done. You can now delete this folder entirely if you like."
