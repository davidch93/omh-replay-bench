"""`bench sets`: the checks and counts `sets check` prints and what `sets list` names, over sets seeded through the
store's set writer; that writer's rules for a write onto a set that exists; and what `sets import` makes of a corpus,
and refuses. Every kit and corpus here is synthetic, built around a real clone (see `conftest.py`), but for the last
test's: the corpora this repo holds."""

import json
import shutil
import tomllib
from pathlib import Path

import pytest

from replay_bench import cli
from replay_bench.adapters import corpus, store
from replay_bench.domain import checks, parse

from support import MAINTAINER_ONLY, Kit, Repo, bench, edit_json, files_under, git, seed_set, snapshot


@pytest.fixture
def first(kit: Kit, data_root: Path) -> Kit:
    """The kit of set `first`, not seeded yet: item `widgets-12`, labelled D1 and D2, whose ambiguous D2 the
    maintainer called `drop`."""
    kit.item("widgets-12", kit.labels()["defects"], calls={"D2": "drop"})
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
        "items/widgets-12/item.json",
        "items/widgets-12/labels.json",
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
    edit_json(first.path / "items" / "widgets-12" / "item.json", lambda item: item.update(note="changed"))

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


@pytest.fixture
def source(tmp_path: Path, data_root: Path, bare_repo: Repo) -> Path:
    """A corpus of one item, `widgets-12`, whose one defect a commit after its head fixed. The config names the field
    root its repo is cloned from, where that clone holds a branch that was never pushed too."""
    local = tmp_path / "fields" / "widgets"
    git("clone", "-q", str(bare_repo.path), str(local))
    git("-C", str(local), "switch", "-q", "-c", "private")
    git("-C", str(local), "commit", "-q", "--allow-empty", "-m", "never pushed")
    config = tmp_path / "xdg" / "omh-replay-bench" / "config.toml"
    fields = f"[fields]\nroots = [{json.dumps(str(local.parent))}]\n"
    config.write_text(config.read_text(encoding="utf-8") + fields, encoding="utf-8")

    corpus_dir = tmp_path / "corpus" / "widgets-reviews"
    item = corpus_dir / "items" / "widgets-12"
    item.mkdir(parents=True)
    (corpus_dir / "set.toml").write_text(
        """\
description = "Synthetic."

[policy]
fixer_sources = ["maintainer"]
detectable_from = ["diff"]
""",
        encoding="utf-8",
    )
    (item / "item.toml").write_text(
        f"""\
key = "widgets-12"
repo = "example/widgets"
head_ref = "fix/trailing-lines"
base_ref = "main"
pre_review_head = "{bare_repo.head}"
pr_body = ""
issues = []
commits = []

[fetch]
base = "{bare_repo.base}"

[[quests]]
id = "issue-7"
ask = '''
# Keep the last line

Input without a "\\n" at its end loses a line.
'''
""",
        encoding="utf-8",
    )
    (item / "labels.toml").write_text(
        f"""\
key = "widgets-12"
labeler = "a person"

[[commits]]
oid = "{bare_repo.fix}"
source = "maintainer"
kind = "defect-fix"
note = "fix"

[[defects]]
id = "D1"
statement = "The last line is dropped."
where = ["a.txt:1"]
class = "behaviour"
severity = "high"
detectable_from = "diff"
origin = "introduced"
fixed_by = ["{bare_repo.fix[:12]}"]
evidence = "The fix keeps it."
ambiguous = false
ambiguity = ""
""",
        encoding="utf-8",
    )
    return corpus_dir


def rewrite(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def commit_later_work(source: Path) -> None:
    """A commit on `main` of the clone `source`'s repo is taken from, after every commit its items name."""
    local = str(source.parents[1] / "fields" / "widgets")
    git("-C", local, "switch", "-q", "main")
    git("-C", local, "commit", "-q", "--allow-empty", "-m", "later work")


def test_a_corpus_imports_as_a_set_the_check_passes(
    source: Path, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench("sets", "import", "corpus", source, "reviews") == cli.Exit.OK
    assert capsys.readouterr().out.startswith("created set reviews: content ")

    assert bench("sets", "check", "reviews") == cli.Exit.OK
    assert {"  strict 1, lenient 1", "problems: none"} <= set(capsys.readouterr().out.splitlines())
    reading = store.read_set(data_root, "reviews")
    assert reading.entries[0].item.quests[0].ask == (
        '# Keep the last line\n\nInput without a "\\n" at its end loses a line.\n'
    )


def test_an_import_takes_only_the_branch_the_items_name(source: Path, data_root: Path) -> None:
    private = git("-C", str(source.parents[1] / "fields" / "widgets"), "rev-parse", "private")

    bench("sets", "import", "corpus", source, "reviews")

    clone = data_root / "sets" / "reviews" / "repos" / "widgets.git"
    assert git("--git-dir", str(clone), "for-each-ref", "--format=%(refname)") == "refs/heads/main"
    assert private not in git("--git-dir", str(clone), "cat-file", "--batch-all-objects", "--batch-check")


def test_importing_an_unchanged_corpus_again_writes_nothing_though_its_repo_moved_on(
    source: Path, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench("sets", "import", "corpus", source, "reviews")
    created = capsys.readouterr().out
    before = snapshot(data_root)
    commit_later_work(source)

    assert bench("sets", "import", "corpus", source, "reviews") == cli.Exit.OK

    assert capsys.readouterr().out == created.replace("created", "unchanged")
    assert snapshot(data_root) == before


def test_one_corpus_gives_one_content_hash_though_its_repo_moved_on(
    source: Path, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench("sets", "import", "corpus", source, "reviews")
    commit_later_work(source)
    bench("sets", "import", "corpus", source, "later")
    capsys.readouterr()

    bench("sets", "check", "reviews")
    first = content_line(capsys)
    bench("sets", "check", "later")

    assert content_line(capsys) == first


def test_importing_a_changed_corpus_onto_its_set_is_refused(source: Path, data_root: Path) -> None:
    bench("sets", "import", "corpus", source, "reviews")
    before = snapshot(data_root)
    rewrite(source / "items/widgets-12/labels.toml", 'severity = "high"', 'severity = "low"')

    assert bench("sets", "import", "corpus", source, "reviews") == cli.Exit.REFUSED

    assert snapshot(data_root) == before


@pytest.mark.parametrize("fault", ["fix-in-ask", "fix-in-head", "commit-missing"])
def test_a_corpus_that_gives_a_fix_away_or_names_no_commit_is_not_imported(
    source: Path, data_root: Path, bare_repo: Repo, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    item, labels = source / "items/widgets-12/item.toml", source / "items/widgets-12/labels.toml"
    match fault:
        case "fix-in-ask":
            rewrite(item, "loses a line.", f"loses a line. See {bare_repo.fix[:8]}.")
        case "fix-in-head":
            rewrite(item, bare_repo.head, bare_repo.qa_fix)
        case _:
            rewrite(labels, bare_repo.fix, "0" * 40)
            rewrite(labels, bare_repo.fix[:12], "0" * 12)

    assert bench("sets", "import", "corpus", source, "reviews") == cli.Exit.FOUND

    assert [line.split(": ")[:3] for line in capsys.readouterr().out.splitlines()] == [["reviews", "widgets-12", fault]]
    assert files_under(data_root) == {}


@pytest.mark.parametrize(
    ("fault", "said"),
    [
        ("no-clone", "no clone of gadgets under the config's [fields] roots"),
        ("two-branches", "widgets-13: the set holds one branch of widgets, main, not release"),
        ("no-item", "holds no item under items/"),
    ],
)
def test_a_corpus_no_set_can_be_made_of_is_not_imported(
    source: Path, data_root: Path, caplog: pytest.LogCaptureFixture, fault: str, said: str
) -> None:
    item = source / "items/widgets-12"
    match fault:
        case "no-clone":
            rewrite(item / "item.toml", "example/widgets", "example/gadgets")
        case "two-branches":
            shutil.copytree(item, source / "items/widgets-13")
            rewrite(source / "items/widgets-13/item.toml", 'key = "widgets-12"', 'key = "widgets-13"')
            rewrite(source / "items/widgets-13/item.toml", 'base_ref = "main"', 'base_ref = "release"')
        case _:
            shutil.rmtree(item)

    assert bench("sets", "import", "corpus", source, "reviews") == cli.Exit.FOUND

    assert said in caplog.text
    assert files_under(data_root) == {}


CORPORA = sorted(info.parent for info in (Path(__file__).parents[1] / "corpus").glob("*/set.toml"))
"""The answer keys under `corpus/`. Its other folder, `tutorials`, holds tasks to do, and no set to import."""


@pytest.mark.parametrize("source", CORPORA, ids=lambda path: path.name)
def test_each_answer_key_in_this_repo_parses_and_its_files_agree(source: Path) -> None:
    parse.parse_corpus_info(store.load_toml(source / "set.toml"), source / "set.toml")
    for directory in (source / "items").glob("*/"):
        item_file, labels_file = directory / corpus.ITEM_FILE, directory / corpus.LABELS_FILE
        item = parse.parse_item(store.load_toml(item_file), item_file)
        labels = parse.parse_labels(store.load_toml(labels_file), labels_file)
        assert checks.check_item(directory.name, item, labels) == []
