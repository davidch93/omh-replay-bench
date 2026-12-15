"""Headless Claude Code, as a matcher runs it: one `claude -p` session per bundle, which sees its prompt, its schema,
the bundle it is handed and one checkout to read, and nothing else on this machine. A host on the maintainer's Claude
subscription runs no session from here: it takes only the version and the variables its server's own `claude` reads.

How each part of the command holds that, as probed on Claude Code 2.1.326 with planted files:

- **`--safe-mode`** loads no `CLAUDE.md`, skill, installed plugin, hook or MCP server of the maintainer's. Without it a
  `CLAUDE.md` in the working directory took over the reply.
- **`--restricted`** confines Read, Grep and Glob to the working directory and the one `--add-dir`, and reads no user,
  project or local settings file. A read of any other path is refused, so the matcher cannot reach the keys root, the
  runs, or another matcher's verdicts.
- **`--tools Read,Grep,Glob`** is the whole tool set: nothing can write, run a command or fetch. `--allowedTools` is
  left out: it only pre-approves, and a bare `Read` rule would approve any path.
- **The working directory** is one fixed, empty directory, never the checkout: with a checkout as its working
  directory, a session without these flags took the project's own `CLAUDE.md` and `AGENTS.md`, nested ones too.
- **The bundle goes on stdin**, because `--tools` and `--add-dir` each take several values and would swallow a prompt
  that followed them.
- No `--bare`: it reads no keychain, so it would need an API key. The session runs on the maintainer's Claude Code
  login, which needs `HOME` and `USER`.
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Literal

from replay_bench.adapters import proc
from replay_bench.domain.model import SessionResult
from replay_bench.domain.parse import FormatError, parse_session_result

PROGRAM = "claude"
TOKEN_VARIABLE = "CLAUDE_CODE_OAUTH_TOKEN"
"""Where Claude Code reads a setup token from, ahead of any login it finds."""
TMP_VARIABLE = "CLAUDE_CODE_TMPDIR"
"""Where Claude Code keeps its sessions' temporary files: without it, `/tmp/claude-<uid>`, whatever `TMPDIR` says."""
TOOLS = ("Read", "Grep", "Glob")
VERSION_TIMEOUT_S = 30.0
GRACE_S = 5.0
"""How long a stopped session has between SIGTERM and SIGKILL."""


class ClaudeError(Exception):
    """A `claude` that cannot say what version it is."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Session:
    """How one session ended: by itself, past its bound, or stopped; its exit code where it exited; the result it
    printed, where it printed one this tool reads, and else why not; and the end of its stderr."""

    ending: Literal["exited", "timeout", "stopped"]
    returncode: int | None
    result: SessionResult | None
    unreadable: str | None
    stderr: str


def argv(*, model: str, prompt: str, schema: str, checkout: Path, budget_usd: float) -> list[str]:
    """The command for one session on `model`: `prompt` as its whole system prompt, `schema` as its output's shape,
    `checkout` its one directory to read, and `budget_usd` the most it may spend."""
    return [
        PROGRAM,
        "-p",
        "--safe-mode",
        "--restricted",
        "--strict-mcp-config",
        "--tools",
        ",".join(TOOLS),
        "--add-dir",
        str(checkout),
        "--system-prompt",
        prompt,
        "--json-schema",
        schema,
        "--model",
        model,
        "--max-budget-usd",
        f"{budget_usd:.4f}",
        "--no-session-persistence",
        "--output-format",
        "json",
    ]


def version(env: Mapping[str, str]) -> str:
    """The version `claude --version` reports, such as `2.1.326`.

    Raises:
        ClaudeError: it exited non-zero or printed nothing.
        proc.ProcError: it cannot be started, or did not answer within its bound.
    """
    done = proc.run([PROGRAM, "--version"], timeout_s=VERSION_TIMEOUT_S, env=env)
    words = done.stdout.split()
    if done.returncode != 0 or not words:
        raise ClaudeError(f"{PROGRAM} --version exited {done.returncode}: {done.stderr.strip()[-300:]}")
    return words[0]


def session(
    command: list[str],
    *,
    message: str,
    cwd: Path,
    env: Mapping[str, str],
    timeout_s: float,
    stopped: Callable[[], bool],
) -> Session:
    """Run one session of `command`, as `argv` builds it, with `message` on its stdin, in `cwd`.

    Raises:
        proc.ProcError: `claude` cannot be started.
    """
    lines: list[str] = []
    streamed = proc.stream(
        command,
        timeout_s=timeout_s,
        env=env,
        cwd=cwd,
        on_line=lines.append,
        stopped=stopped,
        grace_s=GRACE_S,
        stdin=message,
    )
    result, unreadable = _result(lines, cwd)
    return Session(
        ending=streamed.ending,
        returncode=streamed.returncode,
        result=result,
        unreadable=unreadable,
        stderr=streamed.stderr,
    )


def _result(lines: list[str], where: PurePath) -> tuple[SessionResult | None, str | None]:
    """The result line `--output-format json` prints last, parsed; or None and why there is none."""
    printed = [line for line in lines if line.lstrip().startswith("{")]
    if not printed:
        return None, "it printed no result"
    try:
        return parse_session_result(json.loads(printed[-1]), where), None
    except json.JSONDecodeError as error:
        return None, f"its result is not JSON: {error}"
    except FormatError as error:
        return None, f"its result does not read: {error.field}: {error.reason}"
