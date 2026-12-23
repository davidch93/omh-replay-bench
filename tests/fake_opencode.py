"""A stand-in for a host's OpenCode CLI, installed by `tests/test_host.py` where `bench host up` stages the real one.

It answers `--version`, and `serve --hostname 127.0.0.1 --port 0` as OpenCode 2.5.1 does in the ways `bench host`
relies on: it creates the store with its `credential` table, writes the listening line, takes basic auth against
`OPENCODE_PASSWORD`, serves `/api/plugin`, `/api/agent` and `/api/model` for the directory a request names, from what
the host's config asks for (its plugins under 2.5's `plugins` key), lists at `/api/session` the sessions of the runs
made in a directory, and answers `POST /api/session/<id>/interrupt`. It also answers `run`, as `bench run` calls it,
with the events `--format json` streams.

`fake.json` beside the real file sets its version, and may plant a host that differs, read again on every request:
- `model`: the model each role's agent is served with, whatever the config pins;
- `unlisted`: true is a host that does not list the pinned model: a `run` that names it fails, and one that names only
  its agent replies all the same, from whichever model the host falls back on;
- `system`: each role's agent's system prompt;
- `omh`: `missing` serves no OMH, `failed` serves it failed;
- `stray`: true serves a plugin the config does not list, as a host that also loads one from elsewhere would;
- `lazy`: how many first requests of each route answer with an empty list, as a host that has not loaded the directory
  yet does, and one whose providers have not listed their models;
- `fail_boot`: the boot, counting from 1, that exits before it listens;
- `credential_table`: false makes a store with no `credential` table, as a CLI that keeps its credentials elsewhere;
- `runs`: by item key, how its `run` goes (see `run`).

A `claude-agent` model is listed only where the host's `PATH` holds a `claude`, as the real provider asks it for them.

Each boot records its environment in `$XDG_STATE_HOME/fake-env.json`, with the setup token only as its sha256, so no
file of the fake's own holds it; each `run` its call in `fake-runs.jsonl`, and each interrupt its session in
`fake-interrupts`.
"""

import base64
import contextlib
import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SETTINGS = Path(__file__).resolve().with_name("fake.json")
CREDENTIAL_TABLE = """CREATE TABLE IF NOT EXISTS `credential` (
  `id` text PRIMARY KEY, `integration_id` text, `label` text NOT NULL, `value` text NOT NULL,
  `connector_id` text, `method_id` text, `active` integer, `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL
)"""
TOKEN = "CLAUDE_CODE_OAUTH_TOKEN"
SYSTEM = "You are the {agent}: a fake prompt."


def main(argv: list[str]) -> int:
    settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
    if argv == ["--version"]:
        print(f"opencode v{settings['version']}")
        return 0
    if argv == ["serve", "--hostname", "127.0.0.1", "--port", "0"]:  # any other serve is refused, a public one too
        return serve(settings)
    if argv[:1] == ["run"]:
        return run(argv[1:], settings)
    print(f"fake opencode: unexpected arguments {argv}", file=sys.stderr)
    return 2


def serve(settings: dict[str, Any]) -> int:
    state = Path(os.environ["XDG_STATE_HOME"])
    boots = state / "fake-boots"
    boot = int(boots.read_text()) + 1 if boots.exists() else 1
    boots.write_text(str(boot))
    token = {TOKEN: hashlib.sha256(os.environ[TOKEN].encode()).hexdigest()} if TOKEN in os.environ else {}
    (state / "fake-env.json").write_text(json.dumps(dict(os.environ) | token), encoding="utf-8")
    if boot == settings.get("fail_boot"):
        print("fake opencode: planted boot failure", flush=True)
        return 1
    store = Path(os.environ["XDG_DATA_HOME"]) / "opencode" / "opencode.db"
    store.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(store)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        if settings.get("credential_table", True):
            connection.execute(CREDENTIAL_TABLE)
        connection.commit()
    config = json.loads((Path(os.environ["XDG_CONFIG_HOME"]) / "opencode" / "opencode.jsonc").read_text("utf-8"))
    handler = _handler(config, os.environ.get("OPENCODE_PASSWORD", ""), state)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    signal.signal(signal.SIGTERM, _exit)
    print(f"server listening on http://127.0.0.1:{server.server_address[1]}", flush=True)
    with contextlib.suppress(SystemExit):
        server.serve_forever()
    return 0


FINDING = {"message": "parse() drops a last blank line", "path": "a.txt", "line": 1, "severity": "low"}
REPLY = f"Done.\n\n```json\n{json.dumps([FINDING])}\n```"
DEFAULT_RUN: dict[str, Any] = {"steps": [{"cost": 0, "tokens": {"input": 1000, "output": 100}}], "reply": REPLY}


def run(argv: list[str], settings: dict[str, Any]) -> int:
    """`run --server <url> --agent <agent> --model <model> --format json --title <run>/<key> --auto <brief>`, streaming
    events for item `<key>` as `runs.<key>` in `fake.json` plants them, by default one step and a reply with one
    finding:
    - `gh`: arguments the role runs `gh` with, in its directory, its output streamed as a shell call's;
    - `tool`: a tool call's input, streamed before the steps: a shell's where it holds a `command`, else a file read's;
    - `files`: files the role writes, each path's text;
    - `shell`: commands the role then runs in its directory, each an argv, such as a commit and its push;
    - `question`: what the role's own question is answered with, streamed as a failed `question` call;
    - `subagent`: the tokens of a session the role starts, which the stream doesn't show;
    - `steps`: each step's `cost` and `tokens`;
    - `sleep`: seconds to sleep after the first step, once `fake-run-<key>.started` is written;
    - `reply`: the reply's text; `error`: an error streamed in its place, then exit 1;
    - `exit`: the exit code."""
    flags = dict(zip(argv[0::2], argv[1::2], strict=False))
    title, state = flags["--title"], Path(os.environ["XDG_STATE_HOME"])
    key = title.rsplit("/", 1)[1]
    call = {"argv": argv, "cwd": str(Path.cwd()), "password": bool(os.environ.get("OPENCODE_PASSWORD"))}
    call |= {"token": TOKEN in os.environ, "beside": sorted(path.name for path in Path.cwd().parent.iterdir())}
    with (state / "fake-runs.jsonl").open("a", encoding="utf-8") as runs:
        runs.write(json.dumps(call) + "\n")
    plan = DEFAULT_RUN | settings.get("runs", {}).get(key, {})
    held = state / "fake-sessions.jsonl"
    count = len(held.read_text(encoding="utf-8").splitlines()) if held.exists() else 0
    session = f"ses_{key}"
    provider, _, model = flags["--model"].partition("#")[0].partition("/")
    used = [step["tokens"] for step in plan["steps"]] + ([plan["subagent"]] if "subagent" in plan else [])
    with held.open("a", encoding="utf-8") as sessions:
        for number, tokens in enumerate(used, start=count):
            row = {"id": f"ses_{number}", "model": {"providerID": provider, "id": model}, "tokens": tokens}
            sessions.write(json.dumps({"directory": str(Path.cwd()), **row}) + "\n")

    def emit(kind: str, **fields: Any) -> None:
        print(json.dumps({"type": kind, "timestamp": 0, "sessionID": session, **fields}), flush=True)

    if settings.get("unlisted") and "--model" in flags:
        emit("error", error={"type": "provider.no-route", "message": f"Model unavailable: {flags['--model']}"})
        return 1
    emit("step_start", part={})
    if "gh" in plan:
        done = subprocess.run(["gh", *plan["gh"]], capture_output=True, text=True, check=False)
        emit(
            "tool_use",
            part={"tool": "shell", "state": {"input": {"command": "gh"}, "output": done.stdout + done.stderr}},
        )
    if "tool" in plan:
        name = "shell" if "command" in plan["tool"] else "read"
        emit("tool_use", part={"tool": name, "state": {"status": "completed", "input": plan["tool"], "output": ""}})
    for path, text in plan.get("files", {}).items():
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text, encoding="utf-8")
    for command in plan.get("shell", []):
        subprocess.run(command, capture_output=True, check=True)
    if "question" in plan:
        emit("tool_use", part={"tool": "question", "state": {"status": "error", "error": plan["question"]}})
    for number, step in enumerate(plan["steps"]):
        emit("step_finish", part={"reason": "tool-calls", "cost": step["cost"], "tokens": step["tokens"]})
        if number == 0 and "sleep" in plan:
            (state / f"fake-run-{key}.started").write_text("", encoding="utf-8")
            time.sleep(plan["sleep"])
    if "error" in plan:
        emit("error", error={"type": "unknown", "message": plan["error"]})
        return 1
    emit("text", part={"text": plan["reply"]})
    return plan.get("exit", 0)


def _exit(_signum: int, _frame: object) -> None:
    raise SystemExit(0)


def _handler(config: dict[str, Any], password: str, state: Path) -> type:
    expected = "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.headers.get("Authorization") != expected:
                return self._send(401, {"_tag": "UnauthorizedError", "message": "Authentication required"})
            parts = self.path.split("/")
            if parts[:3] != ["", "api", "session"] or parts[4:] != ["interrupt"]:
                return self._send(404, {})
            with (state / "fake-interrupts").open("a", encoding="utf-8") as interrupts:
                interrupts.write(parts[3] + "\n")
            return self._send(200, {"interrupted": True})

        def do_GET(self) -> None:
            settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
            if self.headers.get("Authorization") != expected:
                return self._send(401, {"_tag": "UnauthorizedError", "message": "Authentication required"})
            directory = self.headers.get("x-opencode-directory")
            if not directory:
                return self._send(400, {"message": "no directory"})
            if self.path.startswith("/api/session?"):
                return self._send(200, {"data": _sessions(state, directory)})
            routes = {"/api/plugin": _plugins, "/api/agent": _agents, "/api/model": _models}
            if self.path not in routes:
                return self._send(404, {})
            counter = state / f"fake-requests-{self.path.rsplit('/', 1)[1]}"
            served = int(counter.read_text()) + 1 if counter.exists() else 1
            counter.write_text(str(served))
            loaded = served > settings.get("lazy", 0)
            data = routes[self.path](config, settings) if loaded else []
            return self._send(200, {"location": {"directory": directory}, "data": data})

        def _send(self, status: int, body: object) -> None:
            encoded = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, format: str, *args: object) -> None:  # quiet: the tests read no request log
            pass

    return Handler


def _plugins(config: dict[str, Any], settings: dict[str, Any]) -> list[dict[str, Any]]:
    served = [
        {"id": name, "source": {"type": "builtin"}, "state": {"status": "active"}}
        for name in ("opencode.agent", "opencode.provider")
    ]
    if settings.get("stray"):
        served.append(
            {"id": "stray", "source": {"type": "local", "path": "/elsewhere/stray"}, "state": {"status": "active"}}
        )
    for entry in config.get("plugins", []):
        if settings.get("omh") == "missing":
            continue
        omh: dict[str, Any] = {
            "id": "omh",
            "source": {"type": "local", "path": entry["package"].removeprefix("file://")},
        }
        if settings.get("omh") == "failed":
            served.append(omh | {"state": {"status": "failed", "error": "Plugin failed to load"}})
        else:
            served.append(omh | {"state": {"status": "active"}})
    return served


def _sessions(state: Path, directory: str) -> list[dict[str, Any]]:
    held = state / "fake-sessions.jsonl"
    rows = [json.loads(line) for line in held.read_text("utf-8").splitlines()] if held.exists() else []
    return [row for row in rows if Path(row["directory"]) == Path(directory).resolve()]


def _models(config: dict[str, Any], settings: dict[str, Any]) -> list[dict[str, Any]]:
    """The base's default model and, unless `unlisted`, each the config pins an agent on."""
    pinned = [] if settings.get("unlisted") else [agent.get("model") for agent in config.get("agents", {}).values()]
    named = [model.partition("#")[0].split("/", 1) for model in (config.get("model"), *pinned) if model]
    served = [(provider, model) for provider, model in named if provider != "claude-agent" or shutil.which("claude")]
    return [{"providerID": provider, "id": model, "enabled": True} for provider, model in served]


def _agents(config: dict[str, Any], settings: dict[str, Any]) -> list[dict[str, Any]]:
    def role(agent: str, tier: str, steps: int) -> dict[str, Any]:
        pin = settings.get("model") or config.get("agents", {}).get(agent, {}).get("model") or tier
        provider, model = pin.split("/", 1)
        model, _, variant = model.partition("#")
        served_model = {"id": model, "providerID": provider} | ({"variant": variant} if variant else {})
        system = settings.get("system", SYSTEM.format(agent=agent))
        return {"id": agent, "model": served_model, "system": system, "steps": steps}

    pin = config.get("agents", {}).get("build", {}).get("model")
    build = role("build", pin, 0)["model"] if pin else None
    return [
        {"id": "build", "model": build, "steps": None},  # 2.5.1 serves its own agents with no system key
        *([role("conductor", "tier/frontier", 50)] if config.get("plugins") else []),
        role("reviewer", "tier/frontier", 50),
        role("critic", "tier/frontier", 50),
    ]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
