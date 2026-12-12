"""The reviewer's brief renders byte for byte as the old kits wrote it, shape by shape, points every path into the
item's field checkout at the replay checkout, and refuses a brief that would name a field root anyway; its reply reads
into findings as the old kits read it."""

import json
from pathlib import PurePath
from typing import Any

import pytest

from replay_bench import config
from replay_bench.domain import model, parse
from replay_bench.roles import reviewer

from old_kits import prompts
from support import Load

CHECKOUT = "/hosts/example/work/run-1/widgets-12"
ROOT = PurePath(prompts.FIELD_ROOT.rstrip("/"))
FIELD = f"{ROOT}/widgets"
"""The item's own field checkout, under the one field root."""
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


@pytest.mark.parametrize("synced", [True, False], ids=["synced", "unsynced"])
@pytest.mark.parametrize("shape", ["briefed", "blind"])
def test_the_first_sets_briefs_render_as_its_kit_wrote_them(
    item: dict[str, Any], shape: model.BriefShape, synced: bool
) -> None:
    assert render(item, shape, synced=synced) == prompts.first_prompt(shape, item, CHECKOUT, synced)


def test_a_brief_on_two_quests_reports_each_as_its_kit_wrote_them(item: dict[str, Any]) -> None:
    second = item["quests"][0] | {"id": "ses_quest2", "done_claim": f"Then fixed CRLF in {FIELD}/widgets/parse.py."}
    item["quests"].append(second)

    for shape in ("briefed", "blind"):
        assert render(item, shape) == prompts.first_prompt(shape, item, CHECKOUT, False)


def test_the_second_sets_brief_renders_as_its_kit_wrote_it_worktree_paths_included(document: Load) -> None:
    item = document("item.second-set.json")
    item["quests"][0]["done_claim"] += f" Changed {FIELD}-fix-crlf/widgets/parse.py and {FIELD}/README.md."

    assert render(item, "briefed") == prompts.second_prompt(item, CHECKOUT)


def test_the_commit_message_brief_renders_as_its_kit_wrote_it(document: Load) -> None:
    item = document("item.second-set.json")
    head = next(commit for commit in item["commits"] if commit["oid"] == item["pre_review_head"])
    head |= {"headline": "fix: keep CRLF", "body": "Splits on both.\n\nCo-Authored-By: Someone <x@example.invalid>"}
    printed = f"{head['headline']}\n\n{head['body']}\n"  # as `git show -s --format=%B` prints the message
    kit_item = {"branch": item["head_ref"], "parent": item["fetch"]["base"]}

    assert render(item | {"base_ref": "main"}, "commit-message") == prompts.third_prompt(kit_item, CHECKOUT, printed)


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
