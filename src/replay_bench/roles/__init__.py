"""The roles a run replays: each one's brief and the findings its reply holds.

Each role is a module here, and `RoleModule` is what a run asks of one. `cli/run.py` picks it by the arm's role: the
reviewer's module itself, or a `critic.Critic` that holds what omh printed for each item.
"""

from collections.abc import Callable, Sequence
from pathlib import PurePath
from typing import Protocol

from replay_bench.domain.model import BriefShape, Finding, Item


class RoleModule(Protocol):
    """A role as a run uses it: the brief each item is dispatched with, and the findings its reply holds."""

    @property
    def BriefError(self) -> type[Exception]:
        """What `render` raises for an item it cannot brief."""
        ...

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
        """The brief for `item`."""
        ...

    def parse(self, reply: str) -> tuple[Finding, ...] | None:
        """The findings in `reply`; None for a reply that holds none in the role's shape, which is scored raw."""
        ...


def asked(item: Item, rewritten: Callable[[str], str] = str) -> str:
    """What the user asked for, as a role is told it: each quest's ask, then each issue as it stood when the work
    began, every text through `rewritten`."""
    issues = [
        f"\n\n## Issue #{issue.number} as it stood when the work began: {issue.title}\n\n"
        f"{rewritten(issue.body_at_quest_start)}"
        for issue in item.issues
    ]
    return "\n\n---\n\n".join(rewritten(quest.ask) for quest in item.quests) + "".join(issues)
