"""A Trino server with two tables in hive.default, as strict as a real one about user, catalog and schema."""

import json
import re
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar

TABLES = ["customers", "orders"]
SHOW = re.compile(r"show\s+tables(?:\s+(?:from|in)\s+(?:(\w+)\.)?(\w+))?\s*;?", re.IGNORECASE)


def answer(statement: str, catalog: str | None, schema: str | None) -> dict:
    """The last page of a query: its rows, or the error Trino gives."""
    show = SHOW.fullmatch(statement.strip())
    if show is None:
        return failed(f"line 1:1: mismatched input {statement!r}")
    catalog, schema = show[1] or catalog, show[2] or schema
    if not catalog or not schema:
        return failed("line 1:1: Schema must be specified when session schema is not set")
    if (catalog, schema) != ("hive", "default"):
        return failed(f"line 1:1: Schema '{catalog}.{schema}' does not exist")
    kind = {"rawType": "varchar", "arguments": [{"kind": "LONG", "value": 2147483647}]}
    columns = [{"name": "Table", "type": "varchar", "typeSignature": kind}]
    return {"columns": columns, "data": [[name] for name in TABLES], "stats": {"state": "FINISHED"}}


def failed(message: str) -> dict:
    error = {"message": message, "errorCode": 1, "errorName": "SYNTAX_ERROR", "errorType": "USER_ERROR"}
    return {"error": error, "stats": {"state": "FAILED"}}


class Trino(BaseHTTPRequestHandler):
    page: ClassVar[dict] = {}  # the last page of the one query it serves at a time

    def do_POST(self) -> None:
        statement = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if not self.headers["X-Trino-User"]:
            self.reply(401, {"error": "Basic authentication or X-Trino-User must be sent"})
            return
        Trino.page = answer(statement, self.headers["X-Trino-Catalog"], self.headers["X-Trino-Schema"])
        self.reply(200, {"nextUri": "http://localhost:8080/v1/statement/q/1", "stats": {"state": "QUEUED"}})

    def do_GET(self) -> None:
        self.reply(200, Trino.page)

    def do_DELETE(self) -> None:
        self.reply(204, {})

    def reply(self, status: int, body: dict) -> None:
        data = json.dumps({"id": "q", "infoUri": "http://localhost:8080/ui", **body}).encode() if status != 204 else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    HTTPServer(("localhost", 8080), Trino).serve_forever()
