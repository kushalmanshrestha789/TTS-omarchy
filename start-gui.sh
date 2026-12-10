#!/usr/bin/env bash
# Kokorotts GUI launcher for Linux/Omarchy. Mirrors start-gui.bat.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

PY=""
for candidate in ".venv/bin/python" "venv/bin/python" "app/venv/bin/python"; do
    if [[ -x "$candidate" ]]; then
        PY="$candidate"
        break
    fi
done
if [[ -z "$PY" ]]; then
    if command -v python3 >/dev/null 2>&1; then
        PY="python3"
    else
        echo "[Kokorotts] ERROR: no Python found. Run ./install-omarchy.sh first." >&2
        exit 1
    fi
fi

echo "[Kokorotts] Launching GUI with $PY ..."
echo "[Kokorotts] Loading model - CPU first run takes ~30s, please wait..."
exec "$PY" -m app.main "$@"
