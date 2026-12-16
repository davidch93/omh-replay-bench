"""The Critic's brief for one item, printed by the `critic-brief` script of an omh commit, so this tool never
re-implements what OMH sends its Critic.
"""

import json
from pathlib import Path

from replay_bench.adapters import proc
from replay_bench.domain.model import CriticBrief
from replay_bench.domain.parse import FormatError, parse_critic_brief

SCRIPT = "critic-brief"
TIMEOUT_S = 60.0
"""A few git reads and one diff, done in under a second; the bound only stops a wedged script."""


class CriticBriefError(Exception):
    """A script that failed, is not in the omh commit, or printed what this tool does not read."""


def printed(omh: Path, checkout: Path, base: str, ask: str, *, scratch: Path) -> CriticBrief:
    """What the omh tree at `omh` prints for the change from commit `base` to `checkout`'s work tree, asked for in
    `ask`. `scratch` is a directory for the ask's file and the script's `HOME`, so none of the maintainer's own git or
    bun config reaches it.

    Raises:
        CriticBriefError: as it says.
        proc.ProcError: bun cannot be started, or the script ran past its bound.
    """
    ask_file = scratch / "ask.md"
    ask_file.write_text(ask, encoding="utf-8")
    done = proc.run(
        ["bun", "run", SCRIPT, str(checkout), base, str(ask_file)],
        timeout_s=TIMEOUT_S,
        env={"HOME": str(scratch)},
        cwd=omh,
    )
    if done.returncode != 0:
        detail = " | ".join(done.stderr.strip().splitlines()[-5:]) or "(no output)"
        raise CriticBriefError(f"bun run {SCRIPT} in omh {omh.name[:12]} exited {done.returncode}: {detail}")
    try:
        return parse_critic_brief(json.loads(done.stdout), Path(SCRIPT))
    except (json.JSONDecodeError, FormatError) as error:
        raise CriticBriefError(f"omh {omh.name[:12]} printed no brief this tool reads: {error}") from error
