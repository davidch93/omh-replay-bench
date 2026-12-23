"""Each Sheets script with the arguments that the ask gives it. `--record` prints what the scripts of the base send, for
`expected.json`: there each names a spreadsheet of its own, which reads as ID here."""

import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
import urllib.parse
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

HERE = pathlib.Path(__file__).parent
ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcdefg"
URL = f"https://docs.google.com/spreadsheets/d/{ID}/edit?gid=0#gid=0"
READ = ("read_single_range", "read_multiple_ranges")
WRITE = ("append_value", "write_single_range", "write_single_range_with_columns_dimension", "write_with_formula")
WRITE += ("write_multiple_ranges",)
FORMAT = ("conditional_format", "date_format", "edit_cell_borders")
SCRIPTS = (*READ, *WRITE, *FORMAT)
CREATE = "create_googlesheet_with_service_account"
Ran = dict[str, Any]


def run(script: str, *args: str, rows: object = None) -> Ran:
    env = os.environ | ({} if rows is None else {"ROWS": json.dumps(rows)})
    argv = [sys.executable, str(HERE / "run_script.py"), script, *args]
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60, env=env, check=False)
    return json.loads(done.stdout) if done.returncode == 0 else {"code": done.stderr[-300:], "sent": [], "out": ""}


def credentials() -> None:
    folder = pathlib.Path("credentials")
    folder.mkdir(exist_ok=True)
    google = "https://oauth2.googleapis.com/token"
    expiry = f"{datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=1):%Y-%m-%dT%H:%M:%SZ}"
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    token = {"token": "t", "refresh_token": "r", "token_uri": google, "client_id": "c", "client_secret": "s"}
    (folder / "token.json").write_text(json.dumps({**token, "scopes": scopes, "expiry": expiry}))
    form = serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    key = rsa.generate_private_key(65537, 2048).private_bytes(serialization.Encoding.PEM, *form).decode()
    account = {"type": "service_account", "project_id": "p", "private_key_id": "k", "private_key": key}
    account |= {"client_email": "robot@p.iam.gserviceaccount.com", "client_id": "1", "token_uri": google}
    (folder / "key-file.json").write_text(json.dumps(account))


def seen(ran: Ran) -> Ran:
    """What a script did, with its spreadsheet's id as ID."""
    text = json.dumps([ran["code"], ran["sent"], ran["out"]])
    code, sent, out = json.loads(re.sub(r"(?<=/spreadsheets/)[\w-]{40,}", "ID", text))
    return {"code": code, "sent": sent, "out": out}


def ranges_of(ran: Ran) -> list[str]:
    """Every range that the script's requests name, in the address or in the body."""
    found = []
    for _, uri, body in ran["sent"]:
        address = urllib.parse.urlsplit(uri)
        found += urllib.parse.parse_qs(address.query).get("ranges", [])
        found += re.findall(r"/values/([^/?:]+![^/?:]+(?::[A-Z]+\d+)?)", urllib.parse.unquote(address.path))
        found += [part["range"] for part in (body or {}).get("data", [])]
    return found


def shared(ran: Ran) -> list[tuple[str, str]]:
    bodies = [body for _, uri, body in ran["sent"] if "/permissions" in uri]
    return sorted((body.get("role", ""), body.get("emailAddress", body.get("type", ""))) for body in bodies)


Found = Iterator[tuple[str, bool, Ran]]


def as_before(script: str) -> Found:
    before = json.loads((HERE / "expected.json").read_text(encoding="utf-8"))[script]
    ran = run(script, ID)
    yield f"{script} with an id sends and prints what it did", seen(ran) == before, ran
    ran = run(script, URL)
    yield f"{script} with a URL too", seen(ran) == before, ran
    ran = run(script)
    says_so = ran["code"] == 2 and ran["err"].strip() != "" and not ran["sent"]
    yield f"{script} without a spreadsheet says so, and exits with 2", says_so, ran


def as_many(script: str, *given: Any) -> list[Any]:
    """The first of `given`, or all for a multiple-range script: the ask has those take two or more, never one."""
    return list(given if "multiple" in script else given[:1])


def its_ranges(script: str) -> Found:
    ranges = as_many(script, "Sheet2!B2:C3", "Sheet3!D4:E5")
    ran = run(script, ID, *ranges)
    yield f"{script} takes its range, or both", ran["code"] == 0 and ranges_of(ran) == ranges, ran


def any_range(script: str) -> Found:
    column, ranges = [["left"], ["below"]], as_many(script, "Sheet2!B2:B3", "Sheet3!D4:D5")
    ran = run(script, ID, *ranges, rows=as_many(script, column, column))
    read = ran["code"] == 0 and "left" in ran["out"] and "below" in ran["out"]
    yield f"{script} reads a range of one column", read, ran
    ran = run(script, ID, *ranges, rows=as_many(script, None, column))
    yield f"{script} reads a range with no data", ran["code"] == 0, ran


def new_sheet(script: str) -> Found:
    ran = run(script, "My title")
    titles = [(body or {}).get("properties", {}).get("title") for *_, body in ran["sent"]]
    yield "a new sheet has the title", ran["code"] == 0 and "My title" in titles, ran
    yield "and is shared with nobody", not shared(ran), ran
    ran = run(script, "T", "--writer", "a@x.org", "--writer", "b@x.org", "--reader", "c@x.org")
    people = [("reader", "c@x.org"), ("writer", "a@x.org"), ("writer", "b@x.org")]
    yield "but with each --writer and --reader, and nobody else", shared(ran) == people, ran


def main() -> int:
    credentials()
    if sys.argv[1:] == ["--record"]:
        print(json.dumps({script: seen(run(script)) for script in SCRIPTS}, indent=1))
        return 0
    ranged = (*READ, *WRITE)
    checks = [(as_before, script) for script in SCRIPTS] + [(its_ranges, script) for script in ranged]
    checks += [(any_range, script) for script in READ] + [(new_sheet, CREATE)]
    with ThreadPoolExecutor(8) as pool:
        found = [one for part in pool.map(lambda check: list(check[0](check[1])), checks) for one in part]
    for what, held, ran in found:
        print("ok  " if held else "FAIL", what, "" if held else f"-> {str(ran)[:300]}")
    return 0 if all(held for _, held, _ in found) else 1


if __name__ == "__main__":
    sys.exit(main())
