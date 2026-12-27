#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "============================================"
echo "  RoboOS Core - Startup Launcher (macOS/Linux)"
echo "============================================"

PYTHON_BIN="${PYTHON_BIN:-python3}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "Error: python3 is required but was not found on PATH."
  exit 1
fi

if [ ! -d ".venv" ]; then
  echo "[1/3] Creating virtual environment (.venv)..."
  "$PYTHON_BIN" -m venv .venv
fi

# shellcheck disable=SC1091
source .venv/bin/activate

echo "[2/3] Installing Python dependencies..."
pip install --quiet --upgrade pip
pip install --quiet -r requirements.txt

PORT="${ROBOOS_PORT:-8000}"
URL="http://127.0.0.1:${PORT}"

echo "[3/3] Launching RoboOS Core at ${URL} ..."

# Open browser asynchronously once uvicorn begins listening
(
  for _ in $(seq 1 25); do
    if command -v curl >/dev/null 2>&1 && curl -sf "${URL}/api/presets" >/dev/null 2>&1; then
      if command -v xdg-open >/dev/null 2>&1; then
        xdg-open "$URL" >/dev/null 2>&1 || true
      elif command -v open >/dev/null 2>&1; then
        open "$URL" >/dev/null 2>&1 || true
      fi
      break
    fi
    sleep 0.4
  done
) &

exec uvicorn backend.main:app --host 127.0.0.1 --port "$PORT"
