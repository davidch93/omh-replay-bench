"""One Sheets script, as `python -m` runs it, with a Google of our own under the real client library.

`run_script.py <script> [argument…]` prints one JSON object: the exit code, or the error that ended the script, each
request it sent, and what it printed. `ROWS` is what Google answers a read with, as JSON; a range with no data has no
`values`, as the real one leaves them out."""

import contextlib
import io
import json
import os
import pathlib
import runpy
import sys

import googleapiclient
import httplib2

DOCS = pathlib.Path(googleapiclient.__file__).parent / "discovery_cache" / "documents"
VALUES = [{"values": rows} if rows else {} for rows in json.loads(os.environ.get("ROWS", '[[["a","b","c","d","e"]]]'))]
sent: list[object] = []


def answer(_self: object, uri: str, method: str = "GET", body: str | None = None, **_: object) -> tuple[object, bytes]:
    found = httplib2.Response({"status": "200", "content-type": "application/json"})
    if "discovery" in uri:
        return found, (DOCS / ("drive.v3.json" if "drive" in uri else "sheets.v4.json")).read_bytes()
    if "/token" in uri:
        return found, b'{"access_token": "t", "expires_in": 3600, "token_type": "Bearer"}'
    sent.append([method, uri, json.loads(body) if body else None])
    reply = {"spreadsheetId": "NEW", "id": "p", "updatedCells": 9, "totalUpdatedCells": 9, "replies": [{}, {}]}
    reply |= {"updates": {"updatedCells": 9}, "valueRanges": [{"range": "R", **values} for values in VALUES]}
    return found, json.dumps(reply | VALUES[0]).encode()


httplib2.Http.request = answer
script, *sys.argv[1:] = sys.argv[1:]
sys.argv[0] = script
out, err, code = io.StringIO(), io.StringIO(), 0
with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
    try:
        runpy.run_module(f"python_tutorial.googlesheet_api.{script}", run_name="__main__")
    except SystemExit as ended:
        code = ended.code or 0
    except Exception as error:  # what a user would see as a traceback
        code = repr(error)
print(json.dumps({"code": code, "sent": sent, "out": out.getvalue(), "err": err.getvalue()[-300:]}))
