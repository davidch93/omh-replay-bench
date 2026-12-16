"""Google's sign-in, Sheets and Drive, which the scripts reach through /etc/hosts: `google_stub.py <calls.jsonl>`.

Each consent and each API call goes to the file as one line. The token that a consent gives lives one minute, so the
next script finds it due for a refresh. A refreshed one lives an hour.
"""

import base64
import json
import re
import ssl
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

CALLS = Path(sys.argv[1])
issued: dict[str, str] = {}  # the scopes behind each code, refresh token and access token

# One answer with the fields of every method the scripts call
VALUES = {"range": "Sheet1!A1:E2", "majorDimension": "ROWS", "values": [["1", "2", "3", "4", "5"]] * 2}
COUNTS = {"updatedCells": 9, "updatedRows": 3, "updatedColumns": 3, "totalUpdatedCells": 9}
ANSWER = {**VALUES, **COUNTS, "spreadsheetId": "sheet", "updates": COUNTS, "replies": [{}], "valueRanges": [VALUES] * 2}


class Google(BaseHTTPRequestHandler):
    def handle_call(self) -> None:
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        sent = self.rfile.read(int(self.headers["Content-Length"] or 0)).decode()
        if url.path.endswith("/auth"):
            self.consent(first(query))
        elif url.path.endswith("/token"):
            self.reply(200, token(first(parse_qs(sent))))
        elif "discovery" in url.path:
            self.reply(200, description())
        elif scopes := issued.get((self.headers["Authorization"] or "").removeprefix("Bearer ")):
            query.pop("alt", None)
            call = f"{self.command} {unquote(url.path)}"
            record(call=call, query=query, body=json.loads(sent or "null"), scopes=sorted(scopes.split()))
            self.reply(200, ANSWER)
        else:
            self.reply(401, {"error": {"code": 401, "message": "Request had invalid authentication credentials."}})

    do_GET = do_POST = do_PUT = handle_call

    def consent(self, query: dict[str, str]) -> None:
        """The user agrees: back to the script, with a code that gives a refresh token to offline access only."""
        record(consent=query["scope"])
        code = f"{query.get('access_type', 'online')}-{len(issued)}"
        issued[code] = query["scope"]
        back = {"code": code, **({"state": query["state"]} if "state" in query else {})}
        self.reply(302, {}, f"{query['redirect_uri']}?{urlencode(back)}")

    def reply(self, status: int, body: dict, location: str = "") -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def first(query: dict[str, list[str]]) -> dict[str, str]:
    return {key: values[0] for key, values in query.items()}


def token(form: dict[str, str]) -> dict:
    """A token for a code, for a refresh token, or for a service account's signed claims."""
    if assertion := form.get("assertion"):
        claims = assertion.split(".")[1]
        scopes = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["scope"]
    else:
        scopes = issued[form.get("code") or form["refresh_token"]]
    consented = "code" in form
    number = len(issued)
    issued[f"access-{number}"] = issued[f"refresh-{number}"] = scopes
    answer = {"access_token": f"access-{number}", "token_type": "Bearer", "scope": scopes}
    if consented and form["code"].startswith("offline"):
        answer["refresh_token"] = f"refresh-{number}"
    return {**answer, "expires_in": 60 if consented else 3600}


def description() -> dict:
    """The Sheets API's description, from the copy google-api-python-client installs."""
    import googleapiclient

    documents = Path(googleapiclient.__file__).parent / "discovery_cache/documents"
    return json.loads((documents / "sheets.v4.json").read_text())


def record(**line: object) -> None:
    """One line, with neither the sheet's id nor an address in it."""
    text = re.sub(r"/spreadsheets/[\w-]+", "/spreadsheets/<id>", json.dumps(line, sort_keys=True))
    with CALLS.open("a") as calls:
        calls.write(re.sub(r"[\w.]+@[\w.]+", "<address>", text) + "\n")


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", 443), Google)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain("/tmp/tls.crt", "/tmp/tls.key")
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    server.serve_forever()
