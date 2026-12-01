#!/bin/sh
# Start Document Manager at http://127.0.0.1:8765 (macOS or Linux).
# First run creates a virtualenv and installs dependencies.
set -e
cd "$(dirname "$0")"
PY=${PYTHON:-python3}
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || { echo "Python 3.10+ is required"; exit 1; }
if [ ! -d .venv ]; then
  "$PY" -m venv .venv
  .venv/bin/pip install -q --upgrade pip
  .venv/bin/pip install -q -r requirements.txt
fi
if [ "$(uname)" != "Darwin" ] && ! command -v tesseract >/dev/null 2>&1; then
  echo "Note: Tesseract not found - scanned documents can't be OCR'd locally."
  echo "      Debian/Ubuntu: sudo apt install tesseract-ocr tesseract-ocr-eng tesseract-ocr-osd"
fi
URL="http://127.0.0.1:${DM_PORT:-8765}"
if command -v open >/dev/null 2>&1; then (sleep 1.5 && open "$URL") &
elif command -v xdg-open >/dev/null 2>&1; then (sleep 1.5 && xdg-open "$URL" >/dev/null 2>&1) &
else echo "Open $URL in your browser"; fi
exec .venv/bin/python -m app.main
