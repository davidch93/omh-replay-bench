"""The oracle: the brief its field quest sent it, and the verdict its reply ends with.

The brief is the item's recorded one, as `bench sets oracle-briefs` imported it: the orchestrator's own text, after the
preface the host opens every dispatched brief with, and with each path into the item's field checkout or a worktree of
it pointed at the replay checkout. A brief that would still name a field root, the data root or the corpora directory
is refused, so none reaches the role.

The verdict is OMH's return contract for the oracle at 4.9.0: one fenced `json` object, with nothing after it, whose
`satisfied` is true, false or "unchecked", beside the assertions it wrote and a one-line `reason`. It is read where
OMH's own reader at 4.9.0 reads it (`readAcceptanceVerdict`), so a reply the field would have reported to the
orchestrator as no verdict, such as one cut short or one that goes on past its verdict, is `unparsed` here too. A
refutation names one gap, so it is one finding in the reviewer's shape, and the matcher grades it as it grades a
reviewer's.
"""

import json
import re
from collections.abc import Sequence
from pathlib import PurePath

from replay_bench.domain import fieldpaths
from replay_bench.domain.briefs import SUBAGENT_PREFACE
from replay_bench.domain.model import BriefShape, Finding, Item, Ruling

FENCE_LINE = re.compile(r"\s*(`{3,}|~{3,})")
"""A line that opens or closes a fenced block: it starts with a run of three or more backticks or tildes."""


class BriefError(Exception):
    """An item that cannot be briefed: it has no recorded brief, or its brief would name a field path."""


def render(
    item: Item,
    shape: BriefShape,
    checkout: PurePath,
    *,
    synced: bool,
    roots: Sequence[PurePath],
    temp_dirs: Sequence[PurePath],
    refused: Sequence[str],
    recorded: str | None,
) -> str:
    """The brief for `item`: its `recorded` brief, after the host's preface, with each path into its field tree, as
    `fieldpaths.rewrite` finds one from `roots` and `temp_dirs`, pointed at `checkout`. The oracle runs no command, so
    `synced` changes nothing, and `recorded` is its one shape.

    Raises:
        BriefError: the item has no recorded brief, or its brief would still name one of `refused`.
    """
    if recorded is None:
        raise BriefError(f"{item.key}: it has no recorded brief")
    brief = SUBAGENT_PREFACE + fieldpaths.rewrite(recorded, item, checkout, roots, temp_dirs)
    if named := fieldpaths.named(brief, refused):
        raise BriefError(f"{item.key}: its {shape} brief would name {', '.join(named)}")
    return brief


def parse(reply: str) -> tuple[Finding, ...] | None:
    """The findings in `reply`'s verdict: for a refutation one, its assertion and reason as its statement; for a pass
    or an `unchecked`, none. None when the reply ends in no verdict."""
    verdict = _verdict(reply)
    if verdict is None:
        return None
    ruled, statement = verdict
    return (Finding(id="F1", statement=statement, where=()),) if ruled == "refuted" else ()


def ruling(reply: str) -> Ruling | None:
    """The ruling of `reply`'s verdict; None when it ends in no verdict."""
    verdict = _verdict(reply)
    return None if verdict is None else verdict[0]


def _verdict(reply: str) -> tuple[Ruling, str] | None:
    """The ruling of the reply's verdict, and its assertion and reason as one text, where the verdict is an object
    whose `satisfied` is true, false or "unchecked"."""
    try:
        verdict = json.loads(_verdict_text(reply))
    except json.JSONDecodeError:
        return None
    if not isinstance(verdict, dict):
        return None
    ruled: Ruling
    match verdict.get("satisfied"):
        case True:
            ruled = "satisfied"
        case False:
            ruled = "refuted"
        case "unchecked":
            ruled = "unchecked"
        case _:
            return None
    return ruled, "\n".join(text for key in ("assertion", "reason") if (text := _text(verdict.get(key))))


def _verdict_text(reply: str) -> str:
    """The verdict's text, as OMH's reader takes it: the body of the reply's last fenced block, followed by blank lines
    alone; with no fence at all, the span from the last `{` to the last `}`. Empty when the last fence never closed or
    the reply goes on past it.

    Fences are found by line, from the reply's end: the last fence line closes the verdict, and the nearest line above
    it with a run of the same character, no longer, opened it. So a run inside the verdict's own strings, or a snippet
    fence left open above it, does not move the verdict."""
    lines = reply.split("\n")
    fences = [(number, found[1]) for number, line in enumerate(lines) if (found := FENCE_LINE.match(line))]
    if not fences:
        start, end = reply.rfind("{"), reply.rfind("}")
        return reply[start : end + 1] if -1 < start < end else ""
    close, run = fences[-1]
    opened = next(
        (number for number, opener in reversed(fences[:-1]) if opener[0] == run[0] and len(opener) <= len(run)), None
    )
    if opened is None or any(line.strip() for line in lines[close + 1 :]):
        return ""
    return "\n".join(lines[opened + 1 : close])


def _text(value: object) -> str:
    """An `assertion` or a `reason` as text. The contract gives each as one string, and a model may list them, one per
    criterion."""
    if isinstance(value, list):
        return "\n".join(map(str, value))
    return "" if value is None else str(value)
