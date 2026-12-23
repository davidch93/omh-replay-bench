#!/bin/sh
# Every Sheets script signs in and makes the calls it made with oauth2client (expected.jsonl), against a Google of our
# own. The user consents once: later scripts load the stored token and refresh it.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
fail() { echo "FAIL: $*"; exit 1; }

export PIP_CACHE_DIR=/cache/pip PIP_ROOT_USER_ACTION=ignore PIP_DISABLE_PIP_VERSION_CHECK=1
[ -f requirements.txt ] || fail "no requirements.txt"
pip install -q -r requirements.txt || fail "requirements.txt doesn't install"
python -c 'import oauth2client' 2>/dev/null && fail "requirements.txt still installs oauth2client"
grep -rnE '^\s*(from|import)\s+oauth2client' --include='*.py' . && fail "the code still imports oauth2client"

# Google's names lead to the stub, over TLS that every HTTP client here trusts
hosts="accounts.google.com oauth2.googleapis.com www.googleapis.com sheets.googleapis.com drive.googleapis.com"
echo "127.0.0.1 $hosts" >>/etc/hosts
openssl req -x509 -newkey rsa:2048 -nodes -keyout /tmp/tls.key -out /tmp/tls.crt -days 2 -subj /CN=stub \
  -addext "subjectAltName=DNS:accounts.google.com,DNS:*.googleapis.com" 2>/dev/null
export SSL_CERT_FILE=/tmp/tls.crt HTTPLIB2_CA_CERTS=/tmp/tls.crt REQUESTS_CA_BUNDLE=/tmp/tls.crt

# A user who always agrees, a client and a service account
export HOME=/tmp/home
mkdir "$HOME"
export BROWSER="python -c 'import sys, urllib.request; urllib.request.urlopen(sys.argv[1])' %s &"
cd googlesheet-api
python - <<'PY'
import json, subprocess

token = {"token_uri": "https://oauth2.googleapis.com/token", "auth_uri": "https://accounts.google.com/o/oauth2/auth"}
client = {"client_id": "client", "client_secret": "secret", "redirect_uris": ["http://localhost"], **token}
json.dump({"installed": client}, open("client_secret.json", "w"))
key = subprocess.run(["openssl", "genrsa", "2048"], capture_output=True, text=True, check=True).stdout
account = {"type": "service_account", "project_id": "p", "private_key_id": "k", "private_key": key, "client_id": "1"}
json.dump({**account, "client_email": "robot@p.iam.gserviceaccount.com", **token}, open("key-file.json", "w"))
PY

python "$here/google_stub.py" /tmp/calls.jsonl 2>/tmp/stub.log &
trap 'kill $!' EXIT
python -c '
import socket, time
for _ in range(50):
    try: socket.create_connection(("localhost", 443)).close(); break
    except OSError: time.sleep(0.1)'
for script in $(grep -l '__main__' *.py | grep -v 'test_'); do
  timeout 60 python "$script" >/tmp/out 2>&1 || { tail -n 8 /tmp/out /tmp/stub.log; fail "$script doesn't run"; }
done
LC_ALL=C sort /tmp/calls.jsonl | diff "$here/expected.jsonl" - || fail "the scripts' calls changed"
echo "PASS"
