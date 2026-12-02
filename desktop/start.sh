#!/usr/bin/env sh
set -eu
DESKTOP_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
REPO_ROOT=$(CDPATH= cd -- "$DESKTOP_DIR/.." && pwd)
export SMARTTEST_REPO_ROOT="$REPO_ROOT"
export SMARTTEST_PYTHON="${SMARTTEST_PYTHON:-$REPO_ROOT/.venv/bin/python}"
cd "$DESKTOP_DIR"
npm run build
npm run desktop
