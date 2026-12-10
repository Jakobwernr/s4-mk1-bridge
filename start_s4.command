#!/bin/bash
# Double-click (or run) to start the S4 bridge. Extra options are passed through, e.g.
#   ./start_s4.command --audio --print
cd "$(dirname "$0")"
PY=".venv/bin/python"
[ -x "$PY" ] || PY="python3"
exec "$PY" s4_service.py "$@"
