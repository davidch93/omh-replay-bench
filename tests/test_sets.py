"""`bench sets`: importing both old kits' layouts into sets, re-importing, and the checks and counts `sets check`
prints. Every kit here is synthetic, built around a real bare clone (see `conftest.py`)."""

import logging
import tomllib
from pathlib import Path

import pytest

from replay_bench import cli

from support import bench, edit_json, snapshot


def test_an_import_copies_the_labelled_items_and_the_clones_they_name(
    first_kit: Path, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench("sets", "import", "verifier-replay", first_kit, "first") == cli.Exit.OK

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
    assert "skipped, holding no labels: widgets-13" in capsys.readouterr().out


def test_ambiguous_md_calls_become_the_sets_calls(first_kit: Path, data_root: Path) -> None:
    bench("sets", "import", "verifier-replay", first_kit, "first")

    calls = tomllib.loads((data_root / "sets" / "first" / "calls.toml").read_text(encoding="utf-8"))
    assert calls == {"widgets-12": {"D2": "drop"}}


def test_a_misspelt_call_is_refused_and_no_set_is_written(
    first_kit: Path, data_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    ambiguous = first_kit / "ambiguous.md"
    ambiguous.write_text(ambiguous.read_text(encoding="utf-8").replace("| drop |", "| Drop |"), encoding="utf-8")

    with caplog.at_level(logging.ERROR):
        assert bench("sets", "import", "verifier-replay", first_kit, "first") == cli.Exit.FOUND

    assert "ambiguous.md:5: 'Drop' is not a call" in caplog.text
    assert not (data_root / "sets").exists()


def test_the_second_kits_items_are_joined_to_the_labels_beside_it(second_kit: Path, data_root: Path) -> None:
    assert bench("sets", "import", "2590-replay", second_kit, "second") == cli.Exit.OK

    item = data_root / "sets" / "second" / "items" / "widgets-31"
    assert (item / "item.json").read_bytes() == (second_kit / "items" / "widgets-31" / "item.json").read_bytes()
    labelled = second_kit.parent / "2503-w3" / "read" / "items" / "widgets-31"
    assert (item / "labels.json").read_bytes() == (labelled / "labels.json").read_bytes()
    assert (data_root / "sets" / "second" / "repos" / "widgets.git" / "HEAD").is_file()


@pytest.mark.parametrize(("kind", "kit"), [("verifier-replay", "first_kit"), ("2590-replay", "second_kit")])
def test_an_import_leaves_every_source_file_as_it_was(
    kind: str, kit: str, data_root: Path, request: pytest.FixtureRequest
) -> None:
    source: Path = request.getfixturevalue(kit)
    before = snapshot(source.parent)

    assert bench("sets", "import", kind, source, "imported") == cli.Exit.OK

    assert snapshot(source.parent) == before


def test_importing_an_unchanged_kit_again_writes_nothing(
    first_kit: Path, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench("sets", "import", "verifier-replay", first_kit, "first")
    created = capsys.readouterr().out.splitlines()[0]
    before = snapshot(data_root)

    assert bench("sets", "import", "verifier-replay", first_kit, "first") == cli.Exit.OK

    assert snapshot(data_root) == before
    assert capsys.readouterr().out.splitlines()[0] == created.replace("created", "unchanged")


def test_importing_a_changed_kit_onto_its_set_is_refused_and_the_set_kept(
    first_kit: Path, data_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    bench("sets", "import", "verifier-replay", first_kit, "first")
    before = snapshot(data_root)
    (first_kit / "items" / "widgets-12" / "pre-review.diff").write_text("changed\n", encoding="utf-8")

    with caplog.at_level(logging.ERROR):
        assert bench("sets", "import", "verifier-replay", first_kit, "first") == cli.Exit.REFUSED

    assert snapshot(data_root) == before
    assert str(data_root / "sets" / "first" / "calls.toml") in caplog.text  # the calls a removal would lose


def content_line(capsys: pytest.CaptureFixture[str]) -> str:
    return next(line for line in capsys.readouterr().out.splitlines() if line.startswith("  content "))


def test_one_kit_imported_from_two_paths_gives_one_content_hash(
    first_kit: Path, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench("sets", "import", "verifier-replay", first_kit, "first")
    moved = first_kit.rename(first_kit.with_name("moved"))
    bench("sets", "import", "verifier-replay", moved, "again")
    capsys.readouterr()

    bench("sets", "check", "first")
    first = content_line(capsys)
    bench("sets", "check", "again")

    assert content_line(capsys) == first


def test_a_policy_edit_moves_the_content_hash(
    first_kit: Path, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench("sets", "import", "verifier-replay", first_kit, "first")
    bench("sets", "check", "first")
    before = content_line(capsys)
    set_file = data_root / "sets" / "first" / "set.toml"
    text = set_file.read_text(encoding="utf-8")
    set_file.write_text(text[: text.index("fixer_sources")] + 'fixer_sources = ["maintainer"]\n', encoding="utf-8")

    bench("sets", "check", "first")

    assert content_line(capsys) != before


def test_a_kit_path_toml_must_escape_is_recorded_as_it_is(first_kit: Path, data_root: Path) -> None:
    kit = first_kit.rename(first_kit.with_name('kit "quoted" \\ \u00e9'))

    assert bench("sets", "import", "verifier-replay", kit, "first") == cli.Exit.OK

    recorded = tomllib.loads((data_root / "sets" / "first" / "set.toml").read_text(encoding="utf-8"))
    assert recorded["provenance"]["source"] == str(kit)
    assert bench("sets", "check", "first") == cli.Exit.OK


def test_a_call_edited_in_the_set_survives_a_reimport(first_kit: Path, data_root: Path) -> None:
    bench("sets", "import", "verifier-replay", first_kit, "first")
    calls = data_root / "sets" / "first" / "calls.toml"
    calls.write_text('[widgets-12]\nD2 = "keep"\n', encoding="utf-8")

    assert bench("sets", "import", "verifier-replay", first_kit, "first") == cli.Exit.OK

    assert calls.read_text(encoding="utf-8") == '[widgets-12]\nD2 = "keep"\n'


def test_sets_check_counts_each_set_under_its_own_policy(
    first_kit: Path, second_kit: Path, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench("sets", "import", "verifier-replay", first_kit, "first")
    bench("sets", "import", "2590-replay", second_kit, "second")
    capsys.readouterr()

    assert bench("sets", "check", "first", "second") == cli.Exit.OK

    lines = capsys.readouterr().out.splitlines()
    assert {
        "set first: 1 items, 2 defects, 1 ambiguous, 1 called",
        "  buckets: strict 1, lenient-only 0, pre-existing 0, excluded-fixer 0, called-off 1",
        "set second: 1 items, 4 defects, 1 ambiguous, 0 called",
        "  fixes counted from maintainer; excluded-fixer holds those fixed only by omh-qa",
        "  buckets: strict 1, lenient-only 1, pre-existing 1, excluded-fixer 1, called-off 0",
        "together: 2 sets: 2 items, 6 defects, 2 ambiguous, 1 called",
        "  strict 2, lenient 3",
        "problems: none",
    } <= set(lines)


def test_sets_check_reports_a_commit_the_bare_clone_lacks(
    first_kit: Path, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench("sets", "import", "verifier-replay", first_kit, "first")
    absent = "0" * 40
    edit_json(data_root / "sets/first/items/widgets-12/item.json", lambda item: item.update(pre_review_head=absent))

    assert bench("sets", "check", "first") == cli.Exit.FOUND

    found = f"first: widgets-12: commit-missing: pre_review_head {absent} is not a commit in widgets.git"
    assert found in capsys.readouterr().out.splitlines()


def test_sets_check_reports_a_label_with_an_unknown_class(
    first_kit: Path, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench("sets", "import", "verifier-replay", first_kit, "first")
    labels = data_root / "sets/first/items/widgets-12/labels.json"
    edit_json(labels, lambda value: value["defects"][0].update({"class": "style"}))

    assert bench("sets", "check", "first") == cli.Exit.FOUND

    found = "first: items/widgets-12/labels.json: unreadable: defects[0].class: 'style' is not one of behaviour"
    assert any(line.startswith(found) for line in capsys.readouterr().out.splitlines())


def test_sets_check_reports_an_item_whose_repo_has_no_bare_clone(
    first_kit: Path, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench("sets", "import", "verifier-replay", first_kit, "first")
    edit_json(data_root / "sets/first/items/widgets-12/item.json", lambda item: item.update(repo="example/gadgets"))

    assert bench("sets", "check", "first") == cli.Exit.FOUND

    assert any(line.startswith("first: widgets-12: repo-missing: ") for line in capsys.readouterr().out.splitlines())


def test_sets_check_reports_an_item_file_naming_another_key(
    first_kit: Path, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench("sets", "import", "verifier-replay", first_kit, "first")
    items = data_root / "sets" / "first" / "items"
    (items / "widgets-12").rename(items / "widgets-99")

    assert bench("sets", "check", "first") == cli.Exit.FOUND

    lines = capsys.readouterr().out.splitlines()
    assert "first: widgets-99: key-mismatch: item.json names 'widgets-12'" in lines
    assert "first: widgets-99: key-mismatch: labels.json names 'widgets-12'" in lines


def test_a_suite_holding_one_key_in_two_sets_is_refused_naming_the_key(
    first_kit: Path, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench("sets", "import", "verifier-replay", first_kit, "first")
    bench("sets", "import", "verifier-replay", first_kit, "again")
    (data_root / "suites").mkdir()
    (data_root / "suites" / "pooled.toml").write_text('sets = ["first", "again"]\n', encoding="utf-8")

    assert bench("sets", "check", "--suite", "pooled") == cli.Exit.FOUND

    assert "pooled: widgets-12: key-in-two-sets: in sets first and again" in capsys.readouterr().out.splitlines()


def test_sets_list_names_each_set_and_suite(
    first_kit: Path, second_kit: Path, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench("sets", "import", "verifier-replay", first_kit, "first")
    bench("sets", "import", "2590-replay", second_kit, "second")
    (data_root / "suites").mkdir()
    (data_root / "suites" / "pooled.toml").write_text('sets = ["first", "second"]\n', encoding="utf-8")
    capsys.readouterr()

    assert bench("sets", "list") == cli.Exit.OK

    lines = capsys.readouterr().out.splitlines()
    assert [line.split(";")[0] for line in lines] == [
        "first: 1 items, 2 defects",
        "second: 1 items, 4 defects",
        "suite pooled: first, second",
    ]


def test_sets_check_refuses_a_set_named_twice(
    first_kit: Path, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench("sets", "import", "verifier-replay", first_kit, "first")
    capsys.readouterr()

    assert bench("sets", "check", "first", "first") == cli.Exit.USAGE

    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("argv", [["sets", "check"], ["sets", "check", "first", "--suite", "pooled"]])
def test_sets_check_takes_sets_or_a_suite(argv: list[str], data_root: Path) -> None:
    assert bench(*argv) == cli.Exit.USAGE
