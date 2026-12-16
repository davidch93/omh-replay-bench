#!/bin/sh
# The db-api script lists the tables of hive.default, PyHive's defaults, from a Trino server on localhost:8080.
set -eu
here=$(dirname "$0")
fail() { echo "FAIL: $*"; exit 1; }

export PIP_CACHE_DIR=/cache/pip PIP_ROOT_USER_ACTION=ignore PIP_DISABLE_PIP_VERSION_CHECK=1
[ -f requirements.txt ] || fail "no requirements.txt"
pip install -q -r requirements.txt || fail "requirements.txt doesn't install"
python -c 'import pyhive' 2>/dev/null && fail "requirements.txt still installs PyHive"
grep -rnE '^\s*(from|import)\s+pyhive' --include='*.py' . && fail "the code still imports PyHive"

python "$here/trino_stub.py" 2>/dev/null &
trap 'kill $!' EXIT
python -c '
import socket, time
for _ in range(50):
    try: socket.create_connection(("localhost", 8080)).close(); break
    except OSError: time.sleep(0.1)'

scripts=$(grep -l '__main__' db-api/*.py | grep -v 'test_' || true)
[ -n "$scripts" ] || fail "db-api holds no script"
for script in $scripts; do
  timeout 60 python "$script" >/tmp/out || fail "$script exits $?"
  [ "$(cat /tmp/out)" = "$(printf 'customers\norders')" ] || { cat /tmp/out; fail "$script doesn't print the tables"; }
done
echo "PASS"
