"""A stand-in for `bun`, installed by `support.make_machine` first on the maintainer's `PATH`, where `bench host up`
installs an omh commit's dependencies with it.

It answers `install` and nothing else. Each call is recorded in `calls.jsonl` beside the real file: its arguments,
its directory, and the environment variables it was given. Where `fake-bun.json` beside it plants an `exit`, the
install fails with that code; otherwise it writes `node_modules/.fake-bun` into its directory, as an install leaves
`node_modules` behind.
"""

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main(argv: list[str]) -> int:
    call = {"argv": argv, "cwd": str(Path.cwd()), "env": dict(os.environ)}
    with (HERE / "calls.jsonl").open("a", encoding="utf-8") as calls:
        calls.write(json.dumps(call) + "\n")
    if argv[:1] != ["install"]:
        print(f"fake bun: unexpected arguments {argv}", file=sys.stderr)
        return 2
    settings = HERE / "fake-bun.json"
    if settings.exists() and (code := json.loads(settings.read_text(encoding="utf-8")).get("exit")):
        print("error: lockfile had changes, but lockfile is frozen", file=sys.stderr)
        return code
    installed = Path.cwd() / "node_modules" / ".fake-bun"
    installed.parent.mkdir(exist_ok=True)
    installed.write_text("", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
