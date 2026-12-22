#!/bin/bash
# Double-click to open CloseTie on a Mac. Nothing is installed and nothing leaves this computer.
cd "$(dirname "$0")" || exit 1
PY=""
for c in python3 python3.13 python3.12 python3.11 python3.10 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
    PY="$c"
    break
  fi
done
if [ -z "$PY" ]; then
  echo
  echo "CloseTie needs Python 3.10 or newer, and none was found on this Mac."
  echo
  echo "1. Open your web browser and go to python.org/downloads"
  echo "2. Download the latest Python for macOS and open the installer."
  echo "3. When it finishes, double-click 'Start CloseTie' again."
  echo
  read -r -p "Press Return to close this window. " _
  exit 1
fi
echo "Starting CloseTie. Keep this window open while you work."
PYTHONPATH=src "$PY" -m closetie ui "$@"
status=$?
if [ "$status" -ne 0 ]; then
  read -r -p "CloseTie stopped with a problem (see above). Press Return to close. " _
fi
exit "$status"
