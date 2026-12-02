#!/usr/bin/env sh
set -eu
DESKTOP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
REPO_ROOT=$(CDPATH= cd -- "$DESKTOP_DIR/.." && pwd)
python3 -m venv "$REPO_ROOT/.venv"
"$REPO_ROOT/.venv/bin/python" -m pip install --upgrade pip
"$REPO_ROOT/.venv/bin/python" -m pip install -r "$REPO_ROOT/requirements.txt" -r "$DESKTOP_DIR/backend/requirements.txt"
cd "$DESKTOP_DIR"
npm install
