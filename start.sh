#!/usr/bin/env bash
# Linux launcher. Arguments go to moon_bridge.py, e.g. ./start.sh --serve
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

if ! command -v uv >/dev/null; then
    echo "[ERROR] uv not found. Install it: https://docs.astral.sh/uv/getting-started/installation/" >&2
    exit 1
fi

# uv's own Python ships tkinter, which the file dialogs need; distro Pythons often do not.
[ -x .venv/bin/python ] || uv venv --managed-python --python 3.12 .venv
uv pip install --quiet --python .venv/bin/python -r requirements.txt -c constraints.txt

# Chromium is only the datanodes fallback, so a failed install must not block the GUI.
.venv/bin/python -m playwright install chromium ||
    echo "[WARN] Chromium install failed; datanodes links need Chrome or Edge." >&2

exec .venv/bin/python moon_bridge.py "$@"
