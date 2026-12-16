"""`bench sets`: the checks and counts `sets check` prints and what `sets list` names, over sets seeded through the
store's set writer, and that writer's rules for a write onto a set that exists. Every kit here is synthetic, built
around a real bare clone (see `conftest.py`)."""

import tomllib
from pathlib import Path

import pytest

from replay_bench import cli
from replay_bench.adapters import store

from support import MAINTAINER_ONLY, Kit, bench, edit_json, seed_set, snapshot


@pytest.fixture
def first(kit: Kit, data_root: Path) -> Kit:
    """The kit of set `first`, not seeded yet: item `widgets-12`, labelled D1 and D2, whose ambiguous D2 the
    maintainer called `drop`."""
    kit.item("widgets-12", kit.document("labels.json")["defects"], calls={"D2": "drop"})
    return kit


def test_a_set_holds_its_items_the_clone_they_name_and_its_calls(first: Kit, data_root: Path) -> None:
    seed_set(first)

    written = sorted(
        str(path.relative_to(data_root / "sets" / "first")) for path in (data_root / "sets/first").rglob("*")
    )
    assert [path for path in written if not path.startswith("repos/widgets.git/")] == [
        "calls.toml",
        "items",
        "items/widgets-12",
        "items/widgets-12/fixes",
        "items/widgets-12/fixes/dddddddddddd.patch",
        "items/widgets-12/item.json",
        "items/widgets-12/labels.json",
        "items/widgets-12/pre-review.diff",
        "repos",
        "repos/widgets.git",
        "set.toml",
    ]
    calls = tomllib.loads((data_root / "sets" / "first" / "calls.toml").read_text(encoding="utf-8"))
    assert calls == {"widgets-12": {"D2": "drop"}}


def test_a_write_leaves_every_source_file_as_it_was(first: Kit, data_root: Path) -> None:
    before = snapshot(first.path)

    seed_set(first)

    assert snapshot(first.path) == before


def test_writing_an_unchanged_source_again_writes_nothing(first: Kit, data_root: Path) -> None:
    created = seed_set(first)
    before = snapshot(data_root)

    again = seed_set(first)

    assert snapshot(data_root) == before
    assert (created.outcome, again.outcome, again.content_hash) == ("created", "unchanged", created.content_hash)


def test_writing_a_changed_source_onto_its_set_is_refused_and_the_set_kept(first: Kit, data_root: Path) -> None:
    seed_set(first)
    before = snapshot(data_root)
    (first.path / "items" / "widgets-12" / "pre-review.diff").write_text("changed\n", encoding="utf-8")

    with pytest.raises(store.SetExists) as refused:
        seed_set(first)

    assert snapshot(data_root) == before
    assert str(data_root / "sets" / "first" / "calls.toml") in str(refused.value)  # the calls a removal would lose


def content_line(capsys: pytest.CaptureFixture[str]) -> str:
    return next(line for line in capsys.readouterr().out.splitlines() if line.startswith("  content "))


def test_one_source_written_from_two_paths_gives_one_content_hash(
    first: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_set(first)
    moved = Kit(first.path.rename(first.path.with_name("moved")), first.repo, first.document, first.calls)
    seed_set(moved, "again")

    bench("sets", "check", "first")
    written = content_line(capsys)
    bench("sets", "check", "again")

    assert content_line(capsys) == written


def test_a_policy_edit_moves_the_content_hash(first: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    seed_set(first)
    bench("sets", "check", "first")
    before = content_line(capsys)
    set_file = data_root / "sets" / "first" / "set.toml"
    text = set_file.read_text(encoding="utf-8")
    set_file.write_text(text.replace('["maintainer", "omh-qa"]', '["maintainer"]'), encoding="utf-8")

    bench("sets", "check", "first")

    assert content_line(capsys) != before


def test_a_source_path_toml_must_escape_is_recorded_as_it_is(first: Kit, data_root: Path) -> None:
    quoted = Kit(first.path.rename(first.path.with_name('kit "quoted" \\ é')), first.repo, first.document)

    seed_set(quoted)

    recorded = tomllib.loads((data_root / "sets" / "first" / "set.toml").read_text(encoding="utf-8"))
    assert recorded["provenance"]["source"] == str(quoted.path)
    assert bench("sets", "check", "first") == cli.Exit.OK


def test_a_call_edited_in_the_set_survives_a_rewrite(first: Kit, data_root: Path) -> None:
    seed_set(first)
    calls = data_root / "sets" / "first" / "calls.toml"
    calls.write_text('[widgets-12]\nD2 = "keep"\n', encoding="utf-8")

    assert seed_set(first).outcome == "unchanged"

    assert calls.read_text(encoding="utf-8") == '[widgets-12]\nD2 = "keep"\n'


def test_sets_check_counts_each_set_under_its_own_policy(
    first: Kit, second_kit: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_set(first)
    seed_set(second_kit, "second", MAINTAINER_ONLY)

    assert bench("sets", "check", "first", "second") == cli.Exit.OK

    lines = capsys.readouterr().out.splitlines()
    assert {
        "set first: 1 items, 2 defects, 1 ambiguous, 1 called",
        "  buckets: strict 1, lenient-only 0, pre-existing 0, excluded-fixer 0, out-of-view 0, called-off 1",
        "set second: 1 items, 4 defects, 1 ambiguous, 0 called",
        "  fixes counted from maintainer; excluded-fixer holds those fixed only by omh-qa",
        "  buckets: strict 1, lenient-only 1, pre-existing 1, excluded-fixer 1, out-of-view 0, called-off 0",
        "together: 2 sets: 2 items, 6 defects, 2 ambiguous, 1 called",
        "  strict 2, lenient 3",
        "problems: none",
    } <= set(lines)


def test_sets_check_reports_a_commit_the_bare_clone_lacks(
    first: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_set(first)
    absent = "0" * 40
    edit_json(data_root / "sets/first/items/widgets-12/item.json", lambda item: item.update(pre_review_head=absent))

    assert bench("sets", "check", "first") == cli.Exit.FOUND

    found = f"first: widgets-12: commit-missing: pre_review_head {absent} is not a commit in widgets.git"
    assert found in capsys.readouterr().out.splitlines()


def test_sets_check_reports_a_label_with_an_unknown_class(
    first: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_set(first)
    labels = data_root / "sets/first/items/widgets-12/labels.json"
    edit_json(labels, lambda value: value["defects"][0].update({"class": "style"}))

    assert bench("sets", "check", "first") == cli.Exit.FOUND

    found = "first: items/widgets-12/labels.json: unreadable: defects[0].class: 'style' is not one of behaviour"
    assert any(line.startswith(found) for line in capsys.readouterr().out.splitlines())


def test_sets_check_reports_an_item_whose_repo_has_no_bare_clone(
    first: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_set(first)
    edit_json(data_root / "sets/first/items/widgets-12/item.json", lambda item: item.update(repo="example/gadgets"))

    assert bench("sets", "check", "first") == cli.Exit.FOUND

    assert any(line.startswith("first: widgets-12: repo-missing: ") for line in capsys.readouterr().out.splitlines())


def test_sets_check_reports_an_item_file_naming_another_key(
    first: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_set(first)
    items = data_root / "sets" / "first" / "items"
    (items / "widgets-12").rename(items / "widgets-99")

    assert bench("sets", "check", "first") == cli.Exit.FOUND

    lines = capsys.readouterr().out.splitlines()
    assert "first: widgets-99: key-mismatch: item.json names 'widgets-12'" in lines
    assert "first: widgets-99: key-mismatch: labels.json names 'widgets-12'" in lines


def test_a_suite_holding_one_key_in_two_sets_is_refused_naming_the_key(
    first: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_set(first)
    seed_set(first, "again")
    (data_root / "suites").mkdir()
    (data_root / "suites" / "pooled.toml").write_text('sets = ["first", "again"]\n', encoding="utf-8")

    assert bench("sets", "check", "--suite", "pooled") == cli.Exit.FOUND

    assert "pooled: widgets-12: key-in-two-sets: in sets first and again" in capsys.readouterr().out.splitlines()


def test_sets_list_names_each_set_and_suite(
    first: Kit, second_kit: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_set(first)
    seed_set(second_kit, "second", MAINTAINER_ONLY)
    (data_root / "suites").mkdir()
    (data_root / "suites" / "pooled.toml").write_text('sets = ["first", "second"]\n', encoding="utf-8")

    assert bench("sets", "list") == cli.Exit.OK

    assert capsys.readouterr().out.splitlines() == [
        "first: 1 items, 2 defects; test, imported 2026-11-29",
        "second: 1 items, 4 defects; test, imported 2026-11-29",
        "suite pooled: first, second",
    ]


def test_sets_check_refuses_a_set_named_twice(first: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    seed_set(first)

    assert bench("sets", "check", "first", "first") == cli.Exit.USAGE

    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("argv", [["sets", "check"], ["sets", "check", "first", "--suite", "pooled"]])
def test_sets_check_takes_sets_or_a_suite(argv: list[str], data_root: Path) -> None:
    assert bench(*argv) == cli.Exit.USAGE
