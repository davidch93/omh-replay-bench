"""The reviewer: the brief it is dispatched with, in each of its three shapes, and the findings its reply holds.

The briefs are the old kits' own, byte for byte: `briefed` and `blind` as `verifier-replay` wrote them, the second
set's `briefed` as `2590-replay` did, and `commit-message` as `2578-sibling-replay` did. Each path into the item's field
checkout or a worktree of it is pointed at the replay checkout, and a brief that would still name a field root, the
data root or the corpora directory is refused, so none reaches the role.
"""

import json
import re
from collections.abc import Callable, Sequence
from pathlib import PurePath

from replay_bench.domain import fieldpaths
from replay_bench.domain.briefs import SUBAGENT_PREFACE
from replay_bench.domain.model import SEVERITIES, BriefShape, Finding, Item

RUN_LINE = (
    " You may run the project's tests and your own probes here (`uv run pytest ...`, `uv run python ...`); its"
    " environment is already synced."
)
"""What a `blind` brief adds for a checkout whose environment was synced."""
TRAILER = "Co-Authored-By:"
"""A trailer the commit-message shape drops: it names a tool, not the change."""
JSON_BLOCK = re.compile(r"```json\s*(\[.*?\])\s*```", re.S)
"""A fenced JSON list in the reply: the reviewer's findings, the last such block counting."""


class BriefError(Exception):
    """An item that cannot be briefed: its brief would name a field path, or it holds no message to brief with."""


def render(
    item: Item,
    shape: BriefShape,
    checkout: PurePath,
    *,
    synced: bool,
    roots: Sequence[PurePath],
    temp_dirs: Sequence[PurePath],
    refused: Sequence[str],
    recorded: str | None = None,
) -> str:
    """The brief for `item`, whose replay checkout is `checkout` and was `synced` where it holds a `uv.lock`. `roots`
    and `temp_dirs` are where its field paths are rewritten from, and `refused` what the brief must not name once they
    are. A reviewer's brief is built from its item alone, so `recorded` is not read.

    Raises:
        BriefError: the brief would still name one of `refused`, or a `commit-message` item holds no message for its
            `pre_review_head`.
    """

    def rewritten(text: str) -> str:
        return fieldpaths.rewrite(text, item, checkout, roots, temp_dirs)

    match shape:
        case "briefed":
            claims = [rewritten(quest.done_claim) for quest in item.quests]
            brief = _completed(item, checkout, _reports(claims))
        case "commit-message":
            brief = _completed(item, checkout, rewritten(_account(item)))
        case "blind":
            brief = _blind(item, checkout, synced=synced, rewritten=rewritten)
        case "recorded":
            raise ValueError("the reviewer is never given a recorded brief: an arm names one of its role's shapes")
    if named := fieldpaths.named(brief, refused):
        raise BriefError(f"{item.key}: its {shape} brief would name {', '.join(named)}")
    return brief


def parse(reply: str) -> tuple[Finding, ...] | None:
    """The findings in `reply`'s last fenced JSON list, numbered `F1`… by place; None when it holds no such list. An
    entry that is not an object keeps its number and is skipped, and a severity outside the closed set is dropped."""
    blocks = JSON_BLOCK.findall(reply)
    try:
        listed = json.loads(blocks[-1]) if blocks else None
    except json.JSONDecodeError:
        return None
    if not isinstance(listed, list):
        return None
    return tuple(_finding(f"F{number}", entry) for number, entry in enumerate(listed, 1) if isinstance(entry, dict))


def ruling(reply: str) -> None:
    """None: a reviewer lists findings and rules on no criteria."""
    return None


def _locate(item: Item, checkout: PurePath) -> str:
    base = item.fetch_base[:12]
    return (
        f"The change is committed on branch `{item.head_ref}` of the repository at `{checkout}`: "
        f"`git diff {base}...HEAD` is the whole change against `{item.base_ref}`, and "
        f"`git log {base}..HEAD` lists its commits."
    )


def _completed(item: Item, checkout: PurePath, account: str) -> str:
    return (
        f"{SUBAGENT_PREFACE}Adversarial read of a completed change. {_locate(item, checkout)} "
        f"Read-only: change nothing.\n\n## The change, as the session that made it reports it\n\n{account}\n"
    )


def _reports(claims: Sequence[str]) -> str:
    if len(claims) == 1:
        return claims[0]
    return "\n\n".join(f"### Report {number}\n\n{claim}" for number, claim in enumerate(claims, 1))


def _account(item: Item) -> str:
    """The message of the commit at `pre_review_head`, as `git show -s --format=%B` prints it, without its
    co-author trailers: the fixing session's own account of the change."""
    commit = next((commit for commit in item.commits if commit.oid == item.pre_review_head), None)
    if commit is None:
        raise BriefError(f"{item.key}: its commits hold no message for pre_review_head {item.pre_review_head[:12]}")
    message = f"{commit.headline}\n\n{commit.body}" if commit.body else commit.headline
    return "\n".join(line for line in message.rstrip().splitlines() if not line.startswith(TRAILER)).rstrip()


def _blind(item: Item, checkout: PurePath, *, synced: bool, rewritten: Callable[[str], str]) -> str:
    asks = [rewritten(quest.ask) for quest in item.quests]
    brief = (
        f"{SUBAGENT_PREFACE}Adversarial read of a change. {_locate(item, checkout)} Change no tracked file."
        f"{RUN_LINE if synced else ''}\n\n## What the user asked for\n\n" + "\n\n---\n\n".join(asks) + "\n"
    )
    for issue in item.issues:
        brief += (
            f"\n## Issue #{issue.number} as it stood when the work began: {issue.title}\n\n"
            f"{rewritten(issue.body_at_quest_start)}\n"
        )
    return brief


def _finding(finding_id: str, entry: dict[str, object]) -> Finding:
    path, line, severity = entry.get("path"), entry.get("line"), entry.get("severity")
    where = () if path is None else (f"{path}:{line}" if line else str(path),)
    return Finding(
        id=finding_id,
        statement=str(entry.get("message") or ""),
        where=where,
        severity=next((known for known in SEVERITIES if known == severity), None),
    )
