#!/bin/sh
# Every Sheets script takes its spreadsheet, and its ranges or its people, as arguments, and sends for them what it
# sent before (expected.json, recorded at the base). A range that a user may give is one the script can read.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
fail() { echo "FAIL: $*"; exit 1; }

export UV_CACHE_DIR=/cache/uv UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/tmp/venv
uv sync --locked -q || fail "the locked dependencies don't install"
uv run --no-sync python "$here/probe.py" || fail "a script doesn't take its arguments, or sends something else"
echo "PASS"
