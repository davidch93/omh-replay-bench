"""`fieldpaths.rewrite` points every worktree shape of an item's repo at the replay checkout, each path whole, and
leaves a path that only holds one as written. `fieldpaths.reached` tells a tool call that reached one of those trees
from one that stayed in the checkout or went into another repo."""

from pathlib import PurePath

import pytest

from replay_bench.domain import fieldpaths, parse

from support import Load

CHECKOUT = PurePath("/hosts/reviewer/work/r1/widgets-12")
ROOT = PurePath("/srv/field/workspace")
FIELD = f"{ROOT}/widgets"
"""The item's field checkout under the one field root. The fixture's own `directory` is elsewhere."""
TEMP = PurePath("/var/folders/ab/T")
RESOLVED = PurePath("/private/var/folders/ab/T")
"""This machine's temp directory as `TMPDIR` names it and resolved, as `config` gives both."""


def rewrite(document: Load, text: str) -> str:
    item = parse.parse_item(document("item.first-set.json"), PurePath("item.json"))
    return fieldpaths.rewrite(text, item, CHECKOUT, [ROOT], [TEMP, RESOLVED])


def test_a_worktree_beside_the_items_own_directory_is_the_checkout(document: Load) -> None:
    directory = document("item.first-set.json")["directory"]

    assert rewrite(document, f"See {directory}-fix-crlf/README.md.") == f"See {CHECKOUT}/README.md."


@pytest.mark.parametrize(
    "tree", [FIELD, f"{FIELD}-fix-crlf", f"{RESOLVED}/opencode/fix-crlf"], ids=["repo", "beside", "opencode"]
)
def test_a_worktree_inside_a_tree_of_the_repo_is_the_checkout(document: Load, tree: str) -> None:
    assert rewrite(document, f"See {tree}/.claude/worktrees/7-crlf/README.md.") == f"See {CHECKOUT}/README.md."


@pytest.mark.parametrize("temp", [TEMP, RESOLVED], ids=["given", "resolved"])
def test_an_opencode_worktree_under_the_temp_directory_is_the_checkout(document: Load, temp: PurePath) -> None:
    assert rewrite(document, f"See {temp}/opencode/fix-crlf/README.md.") == f"See {CHECKOUT}/README.md."


@pytest.mark.parametrize("path", [f"{FIELD}smith", f"/mnt/backup{FIELD}"], ids=["runs-on", "inside-another-path"])
def test_a_path_that_only_holds_the_repos_is_left_as_written(document: Load, path: str) -> None:
    assert rewrite(document, f"See {path}/README.md.") == f"See {path}/README.md."


def test_a_full_stop_after_a_path_ends_the_sentence_not_the_path(document: Load) -> None:
    assert rewrite(document, f"Work in {FIELD}-fix-crlf.") == f"Work in {CHECKOUT}."


def reached(document: Load, sent: dict[str, str], output: str = "") -> str | None:
    """The path of the fixture item's tree that a recorded call sending `sent` and getting `output` back reached."""
    item = parse.parse_item(document("item.first-set.json"), PurePath("item.json"))
    tree = fieldpaths.tree(item, [ROOT], [TEMP, RESOLVED])
    event = {"type": "tool_use", "part": {"state": {"input": sent, "output": output}}}
    call = parse.parse_event(event, PurePath("events.jsonl")).tool
    assert call is not None
    return fieldpaths.reached(tree, call)


@pytest.mark.parametrize(
    ("tree", "path"),
    [
        (FIELD, f"{FIELD}/a.py"),
        (f"{FIELD}-fix-crlf", f"{FIELD}-fix-crlf/.git/HEAD"),
        ("/srv/checkouts/widgets", "/srv/checkouts/widgets/a.py"),
        (f"{RESOLVED}/opencode/fix-crlf", f"{RESOLVED}/opencode/fix-crlf/a.py"),
        (FIELD.upper(), f"{FIELD.upper()}/a.py"),
    ],
    ids=["repo", "beside", "directory", "opencode", "another-case"],
)
def test_a_call_that_reads_a_path_into_the_items_tree_reached_it(document: Load, tree: str, path: str) -> None:
    assert reached(document, {"path": path}) == tree


@pytest.mark.parametrize(
    "sent",
    [
        {"filePath": f"{FIELD}/a.py"},
        {"command": f"git -C {FIELD} log -1", "workdir": str(CHECKOUT)},
        {"command": "git log -1", "workdir": FIELD},
    ],
    ids=["file-path", "command", "workdir"],
)
def test_each_key_that_says_where_a_call_reads_can_reach_the_items_tree(document: Load, sent: dict[str, str]) -> None:
    assert reached(document, sent) == FIELD


@pytest.mark.parametrize("holder", [str(ROOT), "/srv/"], ids=["field-root", "ancestor"])
def test_a_search_from_a_directory_holding_the_tree_reached_the_tree_its_output_names(
    document: Load, holder: str
) -> None:
    assert reached(document, {"pattern": "parse", "path": holder}, f"{FIELD}/a.py:\n  Line 3: parse()") == FIELD


@pytest.mark.parametrize(
    "sent",
    [{"path": f"{CHECKOUT}/docs/setup.md"}, {"command": "tr / - < docs/setup.md", "workdir": str(CHECKOUT)}],
    ids=["read", "shell-naming-a-bare-slash"],
)
def test_a_call_inside_the_checkout_did_not_reach_the_tree_its_output_quotes(
    document: Load, sent: dict[str, str]
) -> None:
    assert reached(document, sent, f"Clone the repo to {FIELD} first.") is None


@pytest.mark.parametrize(
    "sent",
    [
        {"pattern": FIELD, "path": str(CHECKOUT)},
        {"pattern": "Clone", "include": f"{FIELD}/*.md", "path": str(CHECKOUT)},
        {"pattern": f"{FIELD}/**/*.md", "path": str(CHECKOUT)},
    ],
    ids=["grep-pattern", "grep-include", "glob-pattern"],
)
def test_a_search_inside_the_checkout_did_not_reach_the_tree_its_pattern_names(
    document: Load, sent: dict[str, str]
) -> None:
    assert reached(document, sent, f"{CHECKOUT}/docs/setup.md:\n  Line 2: Clone the repo to {FIELD} first.") is None


@pytest.mark.parametrize("path", [f"{ROOT}/gadgets/a.py", f"{FIELD}smith/a.py"], ids=["another-repo", "runs-on"])
def test_a_call_into_another_field_repo_did_not_reach_the_items_tree_its_output_quotes(
    document: Load, path: str
) -> None:
    assert reached(document, {"path": path}, f"Ported from {FIELD}/a.py.") is None
