"""The reviewer's brief renders byte for byte as pinned here, shape by shape, points every path into the
item's field checkout at the replay checkout, and refuses a brief that would name a field root anyway; its reply reads
into findings."""

import json
from pathlib import PurePath
from typing import Any

import pytest

from replay_bench import config
from replay_bench.domain import model, parse
from replay_bench.roles import reviewer

from support import Load

CHECKOUT = "/hosts/example/work/run-1/widgets-12"
ROOT = PurePath("/srv/field/workspace")
FIELD = f"{ROOT}/widgets"
"""The item's own field checkout, under the one field root."""
PREFACE = "You are a subagent spawned by another session.\n"


def located(branch: str, base: str) -> str:
    return (
        f"The change is committed on branch `{branch}` of the repository at `{CHECKOUT}`: `git diff {base}...HEAD` is "
        f"the whole change against `main`, and `git log {base}..HEAD` lists its commits."
    )


FIRST = located("fix/trailing-lines", "a" * 12)
"""Where the first set's item's change is, as every brief on it says."""
SECOND = located("feat/strict", "e" * 12)
"""Where the second set's item's change is."""
SYNCED = (
    " You may run the project's tests and your own probes here (`uv run pytest ...`, `uv run python ...`); its "
    "environment is already synced."
)
ASK = f"Make parse() keep a last line with no newline. See {CHECKOUT}/widgets/parse.py."
"""The `item` fixture's ask, its path pointed at the checkout."""
ISSUES = (
    "## Issue #7 as it stood when the work began: parse() drops the last line\n\n"
    f"Input without a trailing newline loses a line. Seen in {CHECKOUT}/README.md.\n\n"
    "## Issue #8 as it stood when the work began: CRLF\n\n"
    "Also CRLF.\n"
)
"""The `item` fixture's issues, as a blind brief ends with them."""
REFUSED = (str(ROOT), "/data", config.CORPORA)


def render(item: dict[str, Any], shape: model.BriefShape, *, synced: bool = False) -> str:
    parsed = parse.parse_item(item, PurePath("item.json"))
    return reviewer.render(
        parsed, shape, PurePath(CHECKOUT), synced=synced, roots=[ROOT], temp_dirs=[], refused=REFUSED
    )


@pytest.fixture
def item(document: Load) -> dict[str, Any]:
    """The first set's item, whose ask, done claim and issue each name a path in its field checkout."""
    item = document("item.first-set.json")
    quest = item["quests"][0]
    quest["ask"] += f" See {FIELD}/widgets/parse.py."
    quest["done_claim"] += f" Changed {FIELD}/widgets/parse.py and {item['directory']}/tests/test_parse.py."
    item["issues"][0]["body_at_quest_start"] += f" Seen in {FIELD}/README.md."
    item["issues"].append(item["issues"][0] | {"number": 8, "title": "CRLF", "body_at_quest_start": "Also CRLF."})
    return item


def test_the_briefed_brief_reports_the_done_claim_with_its_paths_at_the_checkout(item: dict[str, Any]) -> None:
    assert render(item, "briefed") == (
        f"{PREFACE}Adversarial read of a completed change. {FIRST} Read-only: change nothing.\n\n"
        "## The change, as the session that made it reports it\n\n"
        f"parse() now keeps the last line; tests added. Changed {CHECKOUT}/widgets/parse.py and "
        f"{CHECKOUT}/tests/test_parse.py.\n"
    )


@pytest.mark.parametrize("synced", [True, False], ids=["synced", "unsynced"])
def test_the_blind_brief_gives_the_ask_and_each_issue_as_it_stood(item: dict[str, Any], synced: bool) -> None:
    run_line = SYNCED if synced else ""

    assert render(item, "blind", synced=synced) == (
        f"{PREFACE}Adversarial read of a change. {FIRST} Change no tracked file.{run_line}\n\n"
        f"## What the user asked for\n\n{ASK}\n\n{ISSUES}"
    )


def test_a_brief_on_two_quests_gives_each_ones_report_and_ask(item: dict[str, Any]) -> None:
    second = item["quests"][0] | {"id": "ses_quest2", "done_claim": f"Then fixed CRLF in {FIELD}/widgets/parse.py."}
    item["quests"].append(second)

    assert render(item, "briefed") == (
        f"{PREFACE}Adversarial read of a completed change. {FIRST} Read-only: change nothing.\n\n"
        "## The change, as the session that made it reports it\n\n"
        "### Report 1\n\n"
        f"parse() now keeps the last line; tests added. Changed {CHECKOUT}/widgets/parse.py and "
        f"{CHECKOUT}/tests/test_parse.py.\n\n"
        "### Report 2\n\n"
        f"Then fixed CRLF in {CHECKOUT}/widgets/parse.py.\n"
    )
    assert render(item, "blind") == (
        f"{PREFACE}Adversarial read of a change. {FIRST} Change no tracked file.\n\n"
        f"## What the user asked for\n\n{ASK}\n\n---\n\n{ASK}\n\n{ISSUES}"
    )


def test_a_path_into_a_worktree_of_the_field_checkout_points_at_the_checkout(document: Load) -> None:
    item = document("item.second-set.json")
    item["quests"][0]["done_claim"] += f" Changed {FIELD}-fix-crlf/widgets/parse.py and {FIELD}/README.md."

    assert render(item, "briefed") == (
        f"{PREFACE}Adversarial read of a completed change. {SECOND} Read-only: change nothing.\n\n"
        "## The change, as the session that made it reports it\n\n"
        f"Added --strict with tests. Changed {CHECKOUT}/widgets/parse.py and {CHECKOUT}/README.md.\n"
    )


def test_the_commit_message_brief_gives_the_message_without_its_trailers(document: Load) -> None:
    item = document("item.second-set.json")
    head = next(commit for commit in item["commits"] if commit["oid"] == item["pre_review_head"])
    head |= {"headline": "fix: keep CRLF", "body": "Splits on both.\n\nCo-Authored-By: Someone <x@example.invalid>"}

    assert render(item | {"base_ref": "main"}, "commit-message") == (
        f"{PREFACE}Adversarial read of a completed change. {SECOND} Read-only: change nothing.\n\n"
        "## The change, as the session that made it reports it\n\n"
        "fix: keep CRLF\n\nSplits on both.\n"
    )


@pytest.mark.parametrize("shape", model.ROLE_SHAPES["reviewer"])
def test_no_brief_names_the_field_checkout(document: Load, item: dict[str, Any], shape: model.BriefShape) -> None:
    head = {"oid": item["pre_review_head"], "side": "pre", "headline": "fix", "body": f"In {FIELD}/widgets/parse.py."}
    item["commits"] = [head]

    brief = render(item, shape)

    assert (FIELD in brief, CHECKOUT in brief) == (False, True)


@pytest.mark.parametrize(
    ("where", "named"),
    [
        ("ask", f"{ROOT}/other-repo/x.py"),
        ("issue", f"{ROOT}/other-repo/x.py"),
        ("ask", f"/mnt/backup/{config.CORPORA}/sets/first"),
        ("issue", "/data/runs/gpt-1"),
    ],
    ids=["another-repo-in-ask", "another-repo-in-issue", "corpora", "data-root"],
)
def test_a_brief_that_would_still_name_a_refused_path_is_refused(item: dict[str, Any], where: str, named: str) -> None:
    if where == "ask":
        item["quests"][0]["ask"] += f" Compare {named}."
    else:
        item["issues"][0]["body_at_quest_start"] += f" Compare {named}."

    with pytest.raises(reviewer.BriefError, match="its blind brief would name"):
        render(item, "blind")


def test_a_commit_message_item_with_no_message_for_its_head_is_refused(document: Load) -> None:
    item = document("item.first-set.json")
    item["commits"] = [commit for commit in item["commits"] if commit["oid"] != item["pre_review_head"]]

    with pytest.raises(reviewer.BriefError, match="no message for pre_review_head"):
        render(item, "commit-message")


def finding(**fields: object) -> dict[str, object]:
    return {"message": "A defect.", "path": "a.py", "line": 3, "severity": "high"} | fields


def block(entries: object) -> str:
    return f"```json\n{json.dumps(entries)}\n```"


def test_the_last_json_list_in_a_reply_is_its_findings() -> None:
    reply = f"First thoughts:\n{block([finding()])}\nFinal:\n{block([finding(message='B', line=None), 'x', finding()])}"

    assert reviewer.parse(reply) == (
        model.Finding(id="F1", statement="B", where=("a.py",), severity="high"),
        model.Finding(id="F3", statement="A defect.", where=("a.py:3",), severity="high"),
    )


def test_a_severity_outside_the_closed_set_is_dropped_and_a_finding_with_no_path_has_no_place() -> None:
    entry = finding(severity="critical")
    del entry["path"]

    assert reviewer.parse(block([entry])) == (model.Finding(id="F1", statement="A defect.", where=(), severity=None),)


@pytest.mark.parametrize(
    "reply",
    ["No findings block at all.", "```json\n[not json]\n```", "```json\n{}\n```", ""],
    ids=["none", "invalid", "object", "empty"],
)
def test_a_reply_with_no_json_list_holds_no_findings(reply: str) -> None:
    assert reviewer.parse(reply) is None


def test_an_empty_list_is_a_reply_with_no_findings() -> None:
    assert reviewer.parse(block([])) == ()
