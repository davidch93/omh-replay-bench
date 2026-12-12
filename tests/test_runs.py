"""`bench runs import`: an old kit's run becomes a run and its grades one round's, a regrade joins its base run, and
every import that would change what is there is refused. Every kit here is synthetic (see `conftest.py`)."""

import json
import logging
import shutil
from pathlib import Path

import pytest

from replay_bench import cli

from support import Kit, bench, edit_json, snapshot, write_json


@pytest.fixture
def graded(kit: Kit, data_root: Path) -> Kit:
    """A kit with two strict items, set `first` imported from it, and run `gpt` graded on both."""
    kit.item("widgets-1", [kit.defect("D1")])
    kit.item("widgets-2", [kit.defect("D1")])
    kit.reply("gpt", "widgets-1", {"D1": "hit"})
    kit.reply("gpt", "widgets-2", {"D1": "miss"})
    write_json(kit.path / "runs" / "gpt" / "meta.json", {"run": "gpt"})
    (kit.path / "runs" / "gpt" / "aborted").mkdir()
    assert bench("sets", "import", "verifier-replay", kit.path, "first") == cli.Exit.OK
    return kit


def runs_import(kit: Kit, run: str, *argv: str, run_id: str = "gpt") -> int:
    return bench("runs", "import", kit.path / "runs" / run, run_id, "--set", "first", *argv)


def regrade(kit: Kit) -> Path:
    """Kit run `gpt-regrade`: run `gpt`'s findings and grades, byte for byte, as a regrade kit holds them."""
    base, again = kit.path / "runs" / "gpt", kit.path / "runs" / "gpt-regrade"
    again.mkdir()
    for name in ("widgets-1.findings.json", "widgets-2.findings.json", "widgets-1.match.json", "widgets-2.match.json"):
        (again / name).write_bytes((base / name).read_bytes())
    return again


def test_an_import_writes_the_run_and_its_grades_in_the_round(
    graded: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()

    assert runs_import(graded, "gpt", "--round", "6", "--step-bound", "50") == cli.Exit.OK

    run = sorted(path.name for path in (data_root / "runs" / "gpt").iterdir())
    assert run == [
        "manifest.json",
        "meta.json",
        *(f"widgets-{n}.{kind}" for n in (1, 2) for kind in ("events.jsonl", "findings.json", "prompt.md")),
    ]
    grades = sorted(path.name for path in (data_root / "rounds" / "6" / "matches" / "gpt").iterdir())
    assert grades == ["grades.json", "widgets-1.match.json", "widgets-2.match.json"]
    manifest = json.loads((data_root / "runs" / "gpt" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["sets"][0]["id"] == "first"
    assert manifest["step_bound"] == 50
    assert capsys.readouterr().out.splitlines()[-1] == "left in the kit: aborted/"


def test_an_import_leaves_every_kit_file_as_it_was(graded: Kit, data_root: Path) -> None:
    before = snapshot(graded.path)

    assert runs_import(graded, "gpt", "--round", "6") == cli.Exit.OK

    assert snapshot(graded.path) == before


def test_importing_the_same_run_again_writes_nothing(graded: Kit, data_root: Path) -> None:
    runs_import(graded, "gpt", "--round", "6")
    before = snapshot(data_root)

    assert runs_import(graded, "gpt", "--round", "6") == cli.Exit.OK

    assert snapshot(data_root) == before


def test_a_regrade_of_the_same_findings_adds_only_its_round(graded: Kit, data_root: Path) -> None:
    runs_import(graded, "gpt", "--round", "6")
    again = regrade(graded)
    edit_json(again / "widgets-2.match.json", lambda match: match["defects"][0].update(note="graded again"))
    run_before = snapshot(data_root / "runs")

    assert runs_import(graded, "gpt-regrade", "--round", "7") == cli.Exit.OK

    assert snapshot(data_root / "runs") == run_before
    graded_again = data_root / "rounds" / "7" / "matches" / "gpt" / "widgets-2.match.json"
    assert graded_again.read_bytes() == (again / "widgets-2.match.json").read_bytes()


def test_a_regrades_own_record_is_named_as_left_in_the_kit(
    graded: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runs_import(graded, "gpt", "--round", "6")
    write_json(regrade(graded) / "meta.json", {"run": "gpt-regrade"})
    capsys.readouterr()

    assert runs_import(graded, "gpt-regrade", "--round", "7") == cli.Exit.OK

    assert capsys.readouterr().out.splitlines()[-1] == "left in the kit: meta.json"


def test_a_kit_run_with_other_findings_is_refused_under_the_runs_id(
    graded: Kit, data_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    runs_import(graded, "gpt", "--round", "6")
    graded.reply("other", "widgets-1", {"D1": "miss"})
    graded.reply("other", "widgets-2", {"D1": "miss"})
    before = snapshot(data_root)

    with caplog.at_level(logging.ERROR):
        assert runs_import(graded, "other", "--round", "7") == cli.Exit.REFUSED

    assert snapshot(data_root) == before
    assert "holds other findings" in caplog.text


def test_other_grades_for_a_round_the_run_holds_are_refused(
    graded: Kit, data_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    runs_import(graded, "gpt", "--round", "6")
    match = graded.path / "runs" / "gpt" / "widgets-2.match.json"
    match.write_text(match.read_text(encoding="utf-8").replace('"note": ""', '"note": "changed"', 1), encoding="utf-8")
    before = snapshot(data_root)

    with caplog.at_level(logging.ERROR):
        assert runs_import(graded, "gpt", "--round", "6") == cli.Exit.REFUSED

    assert snapshot(data_root) == before
    assert "round '6' already holds other grades of run 'gpt'" in caplog.text


def test_a_run_id_a_round_still_grades_takes_no_other_findings_once_the_run_is_gone(
    graded: Kit, data_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # The other kit run's grades cite the same finding ids, so round 6's grades of the removed run would fit its
    # findings and score them.
    runs_import(graded, "gpt", "--round", "6")
    shutil.rmtree(data_root / "runs" / "gpt")
    graded.reply("other", "widgets-1", {"D1": "hit"}, cost_usd=9.0)
    graded.reply("other", "widgets-2", {"D1": "miss"}, cost_usd=9.0)
    before = snapshot(data_root)

    with caplog.at_level(logging.ERROR):
        assert runs_import(graded, "other", "--round", "7", run_id="gpt") == cli.Exit.REFUSED

    assert snapshot(data_root) == before
    assert "run 'gpt' is not here, yet grades of a run of that id are in round 6," in caplog.text


def test_a_step_bound_other_than_the_runs_is_refused(graded: Kit, data_root: Path) -> None:
    runs_import(graded, "gpt", "--round", "6", "--step-bound", "50")

    assert runs_import(graded, "gpt", "--round", "7", "--step-bound", "40") == cli.Exit.REFUSED

    assert not (data_root / "rounds" / "7").exists()


def test_a_scored_item_with_no_grades_is_refused_and_nothing_written(
    graded: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (graded.path / "runs" / "gpt" / "widgets-2.match.json").unlink()
    capsys.readouterr()

    assert runs_import(graded, "gpt", "--round", "6") == cli.Exit.FOUND

    assert "run gpt: widgets-2: match-missing: " in capsys.readouterr().out
    assert not (data_root / "runs").exists()
    assert not (data_root / "rounds").exists()


def test_an_item_of_the_set_the_run_never_ran_is_refused(
    graded: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (graded.path / "runs" / "gpt" / "widgets-2.findings.json").unlink()
    capsys.readouterr()

    assert runs_import(graded, "gpt", "--round", "6") == cli.Exit.FOUND

    assert "run gpt: widgets-2: findings-missing: the run holds no findings for it" in capsys.readouterr().out


def test_grades_of_an_item_that_timed_out_are_refused(
    graded: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    graded.unscored("gpt", "widgets-2", "timeout")  # the fixture's grades of widgets-2 stay beside it
    capsys.readouterr()

    assert runs_import(graded, "gpt", "--round", "6") == cli.Exit.FOUND

    assert "run gpt: widgets-2: match-unscored: graded, but 'timeout' is not scored" in capsys.readouterr().out


def test_grades_that_miss_a_defect_are_refused(
    graded: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    graded.reply("gpt", "widgets-2", {})
    capsys.readouterr()

    assert runs_import(graded, "gpt", "--round", "6") == cli.Exit.FOUND

    assert "run gpt: widgets-2 D1: defect-ungraded: the key holds it and no grade names it" in capsys.readouterr().out


def test_a_set_with_problems_takes_no_run(graded: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (data_root / "sets" / "first" / "items" / "widgets-1" / "labels.json").write_text("{", encoding="utf-8")
    capsys.readouterr()

    assert runs_import(graded, "gpt", "--round", "6") == cli.Exit.FOUND

    assert capsys.readouterr().out.startswith("first: items/widgets-1/labels.json: unreadable: ")
    assert not (data_root / "runs").exists()
