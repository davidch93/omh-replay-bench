"""OMH's Critic: the first message its omh commit prints for an item, and the findings its reply holds.

Its session here has no `submit` tool, so the brief ends by asking for the payload as the reply's last fenced JSON
block. That is the one thing this tool adds to what a stop in OMH sends.
"""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePath

from replay_bench.domain import fieldpaths
from replay_bench.domain.model import BriefShape, CriticBrief, Finding, Item, Severity

REPLY = (
    "This session has no `submit` tool. End your reply with the payload you would submit, as one fenced ```json block, "
    "and write nothing after it. The payload's JSON Schema:"
)
JSON_BLOCK = re.compile(r"```json\s*(\{.*?\})\s*```", re.S)
"""A fenced JSON object in the reply: the Critic's payload, the last such block counting."""
SEVERITY: Mapping[object, Severity] = {"blocking": "high", "minor": "low"}
"""The Critic's severities as a finding holds them."""


class BriefError(Exception):
    """An item that cannot be briefed: its brief would name a field path."""


@dataclass(frozen=True, slots=True)
class Critic:
    """The role, for one run: `printed` holds what the arm's omh commit printed for each of its items, by key."""

    printed: Mapping[str, CriticBrief]

    @property
    def BriefError(self) -> type[Exception]:
        return BriefError

    def render(
        self,
        item: Item,
        shape: BriefShape,
        checkout: PurePath,
        *,
        synced: bool,
        roots: Sequence[PurePath],
        temp_dirs: Sequence[PurePath],
        refused: Sequence[str],
    ) -> str:
        """The brief for `item`. It names no checkout, and its field paths are never rewritten: a set whose asks name
        one is refused.

        Raises:
            BriefError: the brief would name one of `refused`.
        """
        printed = self.printed[item.key]
        brief = f"{printed.message}\n{REPLY}\n\n{json.dumps(dict(printed.schema))}\n"
        if named := fieldpaths.named(brief, refused):
            raise BriefError(f"{item.key}: its {shape} brief would name {', '.join(named)}")
        return brief

    def parse(self, reply: str) -> tuple[Finding, ...] | None:
        """The defects of `reply`'s last fenced JSON object, numbered `F1`… by place; None when it holds no such list.
        An entry that is not an object keeps its number and is skipped."""
        blocks = JSON_BLOCK.findall(reply)
        try:
            defects = json.loads(blocks[-1]).get("defects") if blocks else None
        except json.JSONDecodeError:
            return None
        if not isinstance(defects, list):
            return None
        return tuple(
            _finding(f"F{number}", entry) for number, entry in enumerate(defects, 1) if isinstance(entry, dict)
        )


def _finding(finding_id: str, entry: dict[str, object]) -> Finding:
    path, line = entry.get("path"), entry.get("line")
    return Finding(
        id=finding_id,
        statement=str(entry.get("why") or ""),
        where=() if path is None else (f"{path}:{line}" if line else str(path),),
        severity=SEVERITY.get(entry.get("severity")),
    )
