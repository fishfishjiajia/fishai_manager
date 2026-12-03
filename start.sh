#!/usr/bin/env sh
# Linux / macOS launcher. Extra arguments are passed through, e.g. ./start.sh --port 9000
cd "$(dirname "$0")" || exit 1
if command -v python3 >/dev/null 2>&1; then PY=python3; else PY=python; fi
exec "$PY" run.py "$@"
