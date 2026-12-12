"""The roles a run replays: each one's brief and the findings its reply holds.

Each role is a module here, and `RoleModule` is what a run asks of one. `cli/run.py` picks the module by the arm's role.
"""

from collections.abc import Sequence
from pathlib import PurePath
from typing import Protocol

from replay_bench.domain.model import BriefShape, Finding, Item, Ruling


class RoleModule(Protocol):
    """A role's module, as a run uses it: the brief each item is dispatched with, and the findings its reply holds."""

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
        recorded: str | None,
    ) -> str:
        """The brief for `item`. `recorded` is the brief its field quest sent the role, where one was recorded."""
        ...

    def parse(self, reply: str) -> tuple[Finding, ...] | None:
        """The findings in `reply`; None for a reply that holds none in the role's shape, which is scored raw."""
        ...

    def ruling(self, reply: str) -> Ruling | None:
        """The ruling `reply` gives, for a role that rules on its brief's criteria; None otherwise."""
        ...
