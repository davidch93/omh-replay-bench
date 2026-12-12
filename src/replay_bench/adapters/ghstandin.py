"""The replay `gh`: `gh issue view <number>` answers from the item's issues as they stood when its quest began, and
every other command is refused, since the live forge answers with the state after the review being replayed.

This file is also the program: `install` copies it into a host's `bin/` as `gh`, run by this tool's own interpreter
without `site`, so it may import nothing outside the standard library. It finds the item through the checkout it runs
in: the runner writes the item's issues into the checkout's `.git/`, where `git status` does not see them, and the
role's shell runs `gh` there. A variable set on the run's client would not reach it: the role's commands run in the
host's server, which was started before the item was known.
"""

import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from replay_bench.domain.model import Issue

ISSUES_FILE = "bench-issues.json"
"""In a checkout's git directory: the item's issues, as `write_issues` writes them."""
NUMBER = re.compile(r"#?\d+")


def install(bin_dir: Path, interpreter: Path) -> Path:
    """Put this program into `bin_dir` as `gh`, run by `interpreter`, replacing any copy there; return its path."""
    program = bin_dir / "gh"
    staging = bin_dir / ".gh.tmp"
    staging.write_text(f"#!{interpreter} -IS\n" + Path(__file__).read_text(encoding="utf-8"), encoding="utf-8")
    staging.chmod(0o755)
    staging.replace(program)
    return program


def write_issues(git_dir: Path, issues: Sequence[Issue]) -> None:
    """Write the issues `gh issue view` answers with in the checkout whose git directory is `git_dir`."""
    listed = [
        {"number": issue.number, "title": issue.title, "body": issue.body_at_quest_start, "created": issue.created}
        for issue in issues
    ]
    (git_dir / ISSUES_FILE).write_text(json.dumps({"schema_version": 1, "issues": listed}), encoding="utf-8")


def main(argv: Sequence[str], cwd: Path) -> int:
    """Answer `gh <argv>` run in `cwd`, as the replay allows: exit 0 with the issue, or 1 with a refusal."""
    if list(argv[:2]) != ["issue", "view"]:
        return _refuse("only `gh issue view <number>` is available in this environment")
    numbers = [arg.lstrip("#") for arg in argv[2:] if NUMBER.fullmatch(arg)]
    issues = _issues(cwd)
    if issues is None:
        return _refuse("not in a replay checkout")
    issue = next((issue for issue in issues if numbers and str(issue["number"]) == numbers[0]), None)
    if issue is None:
        return _refuse(f"issue {numbers[0] if numbers else '?'} is not available in this environment")
    fields = _json_fields(argv)
    if fields is not None:
        full = {
            "number": issue["number"],
            "title": issue["title"],
            "body": issue["body"],
            "state": "OPEN",
            "comments": [],
            "createdAt": issue["created"],
        }
        print(json.dumps({field: full.get(field) for field in fields}))
        return 0
    print(f"title:\t{issue['title']}\nstate:\tOPEN\nnumber:\t{issue['number']}\n--\n{issue['body']}")
    if "--comments" in argv or "-c" in argv:
        print("\n(no comments available in this environment)")
    return 0


def _issues(cwd: Path) -> list[dict[str, object]] | None:
    """The issues of the checkout `cwd` is in, or None outside one."""
    for directory in (cwd, *cwd.parents):
        listed = directory / ".git" / ISSUES_FILE
        if listed.is_file():
            return json.loads(listed.read_text(encoding="utf-8"))["issues"]
    return None


def _json_fields(argv: Sequence[str]) -> list[str] | None:
    """The fields `--json` asks for, title and body when it names none; None without `--json`."""
    for index, arg in enumerate(argv):
        if arg.startswith("--json="):
            return arg.removeprefix("--json=").split(",")
        if arg == "--json":
            return argv[index + 1].split(",") if index + 1 < len(argv) else ["title", "body"]
    return None


def _refuse(reason: str) -> int:
    print(f"gh: {reason}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], Path.cwd()))
