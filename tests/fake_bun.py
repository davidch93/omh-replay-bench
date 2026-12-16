"""A stand-in for `bun`, installed by `support.make_machine` first on the maintainer's `PATH`, where `bench host up`
installs the CLI and an omh commit's dependencies with it.

It answers `install`, `add` and `run critic-brief <repo> <commit> <ask-file>`, and nothing else. Each call is recorded
in `calls.jsonl` beside the real file: its arguments, its directory, and the environment variables it was given.
`fake-bun.json` beside it plants how they go:
- `exit`: an `install` or an `add` fails with that code;
- `raced`, a path: an `install` then also copies its directory there, as another host's `bench host up` on the same
  commit places its tree while this one installs;
- `cli`, a path: the package an `add` installs as this platform's binary of the CLI;
- `brief`: what a `run critic-brief` prints in place of its own, or null to fail as a commit without the script does.

An `install` writes `node_modules/.fake-bun` into its directory, as a real one leaves `node_modules` behind. A
`run critic-brief` prints a message that holds the commit, the repo's `a.txt` and the ask.
"""

import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main(argv: list[str]) -> int:
    call = {"argv": argv, "cwd": str(Path.cwd()), "env": dict(os.environ)}
    with (HERE / "calls.jsonl").open("a", encoding="utf-8") as calls:
        calls.write(json.dumps(call) + "\n")
    planted = HERE / "fake-bun.json"
    settings = json.loads(planted.read_text(encoding="utf-8")) if planted.exists() else {}
    if argv[:2] == ["run", "critic-brief"]:
        repo, commit, ask = argv[2:]
        message = f"Review {commit}, now {(Path(repo) / 'a.txt').read_text()!r}, asked: {Path(ask).read_text()}"
        printed = settings.get("brief", {"message": message, "schema": {"type": "object"}})
        if printed is None:
            print('error: Script not found "critic-brief"', file=sys.stderr)
            return 1
        print(json.dumps(printed))
        return 0
    if argv[:1] not in (["install"], ["add"]):
        print(f"fake bun: unexpected arguments {argv}", file=sys.stderr)
        return 2
    if code := settings.get("exit"):
        print("error: lockfile had changes, but lockfile is frozen", file=sys.stderr)
        return code
    if argv[0] == "add":
        shutil.copytree(settings["cli"], Path.cwd() / "node_modules" / "@opencode" / "cli-fake")
        return 0
    installed = Path.cwd() / "node_modules" / ".fake-bun"
    installed.parent.mkdir(exist_ok=True)
    installed.write_text("", encoding="utf-8")
    if raced := settings.get("raced"):
        shutil.copytree(Path.cwd(), raced)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
