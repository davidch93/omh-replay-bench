"""One item's role, run by the host's own CLI as a client of the host's server: `opencode run` in the item's checkout,
its events streamed back as JSON lines.

`--auto` approves every permission ask no rule denies, so the run never waits on a person; what the role may not do is
the agent's own rules' to deny, and the runner's leak audit reads every tool call the run made.
"""

from collections.abc import Callable, Mapping
from pathlib import Path

from replay_bench.adapters import proc

STOP_GRACE_S = 10.0
"""Between SIGTERM and SIGKILL, when the runner stops a run."""


def run(
    binary: Path,
    *,
    url: str,
    password: str,
    agent: str,
    model: str,
    title: str,
    brief: str,
    cwd: Path,
    env: Mapping[str, str],
    timeout_s: float,
    on_line: Callable[[str], None],
    stopped: Callable[[], bool],
) -> proc.Streamed:
    """Run `brief` as agent `agent` on the server at `url`, in the session titled `title`, with `cwd` as the session's
    directory, and hand each line it prints to `on_line`. `env` is the host's environment.

    `model` is the one the agent is served with, as a pin spells it. It is named though the agent pins it: a server that
    does not list an agent's model runs the agent on another, its default or one it offers for free, and exits 0. One
    that does not list a model the command names fails the run.

    Raises:
        proc.ProcError: the CLI cannot be started.
    """
    argv = [
        str(binary),
        "run",
        "--server",
        url,
        "--agent",
        agent,
        "--model",
        model,
        "--format",
        "json",
        "--title",
        title,
        "--auto",
        brief,
    ]
    return proc.stream(
        argv,
        timeout_s=timeout_s,
        env={**env, "OPENCODE_PASSWORD": password},
        cwd=cwd,
        on_line=on_line,
        stopped=stopped,
        grace_s=STOP_GRACE_S,
    )
