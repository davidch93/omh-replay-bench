"""`bench match draw` and `bench match agree`: grades drawn from a round where two of its matchers fall apart on hit or
not, or sampled from those its pair agree on, called blind by a person, and those calls compared with every matcher of
the round. Every round here is synthetic (see `support.py`): two runs on set `first`, prepped as round `m` with seed
7."""

import json
import logging
import re
import tomllib
from pathlib import Path
from typing import Any

import pytest

from replay_bench import cli
from replay_bench.adapters import git, proc

from support import RUNS, Kit, Roots, bench, by_hand, edit_json, files_under, imported, prep, report

W1, W2 = "widgets-1", "widgets-2"
NOTE = "NOTE-OF-A-MATCHER"
"""A matcher's own words, planted in every note and reason of its verdicts: no file a person reads may hold them."""


@pytest.fixture
def graded_three(graded: Kit, roots: Roots) -> Roots:
    """Round `m` of `graded`, every side of a bundle graded alike by hand by three matchers:

    - `m1`: widgets-1 D1 hit, D2 miss; widgets-2 D1 hit.
    - `m2`: widgets-1 D1 partial, D2 partial; widgets-2 D1 hit.
    - `m3`: widgets-1 D1 hit, D2 hit; widgets-2 D1 miss.

    So `m1` and `m2` fall apart on hit or not on widgets-1 D1 alone (D2 is a dispute, of partial and miss), and `m2`
    and `m3` on all three defects."""
    assert prep() == cli.Exit.OK
    planted = {
        "m1": {W1: {"D1": "hit", "D2": "miss"}, W2: {"D1": "hit"}},
        "m2": {W1: {"D1": "partial", "D2": "partial"}, W2: {"D1": "hit"}},
        "m3": {W1: {"D1": "hit", "D2": "hit"}, W2: {"D1": "miss"}},
    }
    for matcher, by_key in planted.items():
        for key, grades in by_key.items():
            by_hand(roots, matcher, key, grades)
            edit_json(roots.verdict(matcher, key), _noted)
    return roots


def _noted(verdict: dict[str, Any]) -> dict[str, Any]:
    for side in verdict["sides"]:
        for defect in side["defects"]:
            defect["note"] = NOTE
        for extra in side["extra"]:
            extra["note"] = extra["why"] = NOTE
    return verdict


def draw(*splits: tuple[str, str], calibration: str = "q1", by: str = "maintainer") -> int:
    flags = [part for pair in splits for part in ("--split", *pair)]
    return bench("match", "draw", "m", calibration, "--by", by, *flags)


def calibration_dir(roots: Roots, calibration: str = "q1") -> Path:
    return roots.round() / "calibrations" / calibration


def drawn(roots: Roots, calibration: str = "q1") -> list[str]:
    value = json.loads((calibration_dir(roots, calibration) / "calibration.json").read_text(encoding="utf-8"))
    return [f"{spot['key']} {spot['side']} {spot['defect']}" for spot in value["spots"]]


def header(spot: str) -> str:
    """The calls file's table header for `spot`, named `<key> <side> <defect>` as `drawn` gives it."""
    return "[" + ".".join(json.dumps(part) for part in spot.split(" ", 2)) + "]"


def call(roots: Roots, calls: dict[str, tuple[str, str]], calibration: str = "q1") -> None:
    """Write the person's `calls`, by grade, as `(grade, why)`, in place of the calls file `bench match draw` wrote."""
    tables = [
        f"{header(spot)}\ngrade = {json.dumps(grade)}\nwhy = {json.dumps(why)}\n"
        for spot, (grade, why) in calls.items()
    ]
    (calibration_dir(roots, calibration) / "calls.toml").write_text("\n".join(tables), encoding="utf-8")


def agreement_with(found: dict[str, Any], matcher: str) -> dict[str, Any]:
    return next(entry for entry in found["agreements"] if entry["matchers"][1] == matcher)


def confusion(entry: dict[str, Any]) -> dict[tuple[str, str], int]:
    return {(cell["grades"][0], cell["grades"][1]): cell["n"] for cell in entry["confusion"] if cell["n"]}


def test_draw_takes_each_grade_a_split_falls_apart_on_hit_or_not_once_in_the_rounds_order(
    graded_three: Roots, capsys: pytest.CaptureFixture[str]
) -> None:
    assert draw(("m1", "m2"), ("m2", "m3")) == cli.Exit.OK

    sides = sorted(side["side"] for side in graded_three.bundle(W1)["sides"])
    assert drawn(graded_three) == [
        *(f"{W1} {side} {defect}" for side in sides for defect in ("D1", "D2")),
        *(f"{W2} {side} D1" for side in sides),
    ]
    assert "m1 and m2 on 2; m2 and m3 on 6" in capsys.readouterr().out


def test_a_dispute_that_moves_no_hit_is_not_drawn(graded_three: Roots) -> None:
    assert draw(("m1", "m2")) == cli.Exit.OK

    sides = sorted(side["side"] for side in graded_three.bundle(W1)["sides"])
    assert drawn(graded_three) == [f"{W1} {side} D1" for side in sides]


def test_the_sheet_and_the_calls_file_hold_no_matchers_words_no_run_and_no_called_grade(graded_three: Roots) -> None:
    assert draw(("m2", "m3")) == cli.Exit.OK

    written = files_under(calibration_dir(graded_three))
    assert sorted(written) == ["calibration.json", "calls.toml", "sheet.md"]
    assert [name for name, content in written.items() for word in (NOTE, *RUNS) if word.encode() in content] == []
    calls = tomllib.loads(written["calls.toml"].decode())
    tables = {
        f"{key} {side} {defect}": entry
        for key, sides in calls.items()
        for side, defects in sides.items()
        for defect, entry in defects.items()
    }
    assert list(tables) == drawn(graded_three)
    assert {(entry["grade"], entry["why"]) for entry in tables.values()} == {("", "")}


def test_the_sheet_sets_out_each_drawn_defect_its_sides_findings_and_the_items_tree(
    graded_three: Roots, kit: Kit
) -> None:
    assert draw(("m1", "m2")) == cli.Exit.OK

    sheet = (calibration_dir(graded_three) / "sheet.md").read_text(encoding="utf-8")
    defect, finding = kit.defect("D1"), graded_three.bundle(W1)["sides"][0]["findings"][0]
    assert defect["statement"] in sheet
    assert defect["evidence"] in sheet
    assert finding["statement"] in sheet
    tree = graded_three.match / "checkouts" / "first" / W1
    assert f"Tree: `{tree}`" in sheet
    assert (tree / "a.txt").read_text(encoding="utf-8") == "head\n"
    assert f"## {W2}" not in sheet


def test_agree_on_the_calls_file_as_drawn_lists_every_grade_as_left_to_call(
    graded_three: Roots, capsys: pytest.CaptureFixture[str]
) -> None:
    assert draw(("m1", "m2")) == cli.Exit.OK
    capsys.readouterr()

    assert bench("match", "agree", "m", "q1") == cli.Exit.FOUND

    out = capsys.readouterr().out
    assert [spot for spot in drawn(graded_three) if f"{spot}: call-missing" not in out] == []


def test_agree_shows_no_matchers_grade_until_every_drawn_grade_is_called(
    graded_three: Roots, capsys: pytest.CaptureFixture[str]
) -> None:
    assert draw(("m1", "m2")) == cli.Exit.OK
    first, second = drawn(graded_three)
    call(graded_three, {first: ("hit", "names the line")})
    capsys.readouterr()

    assert bench("match", "agree", "m", "q1", "--json") == cli.Exit.FOUND

    out = capsys.readouterr().out
    assert f"{second}: call-missing" in out
    assert [name for name in ("m1", "m2", "m3") if name in out] == []


def test_agree_compares_the_calls_with_every_matcher_of_the_round_on_the_drawn_grades_alone(
    graded_three: Roots, capsys: pytest.CaptureFixture[str]
) -> None:
    assert draw(("m1", "m2")) == cli.Exit.OK
    first, second = drawn(graded_three)
    call(graded_three, {first: ("partial", "raises it as a risk"), second: ("hit", "names the line")})

    found = report(capsys, "match", "agree", "m", "q1")

    assert found["calls"] == {"hit": 1, "partial": 1, "miss": 0}
    assert [entry["matchers"] for entry in found["agreements"]] == [["maintainer", name] for name in ("m1", "m2", "m3")]
    with_m1, with_m2 = agreement_with(found, "m1"), agreement_with(found, "m2")
    assert (with_m1["bundles"], with_m1["compared"], with_m1["agreed"], with_m1["hit_agreed"]) == (1, 2, 1, 1)
    assert confusion(with_m1) == {("partial", "hit"): 1, ("hit", "hit"): 1}
    assert confusion(with_m2) == {("partial", "partial"): 1, ("hit", "partial"): 1}
    assert agreement_with(found, "m3") | {"matchers": None} == with_m1 | {"matchers": None}
    assert [(grade["call"], grade["matchers"]) for grade in found["grades"]] == [
        ({"grade": "partial", "why": "raises it as a risk"}, {"m1": "hit", "m2": "partial", "m3": "hit"}),
        ({"grade": "hit", "why": "names the line"}, {"m1": "hit", "m2": "partial", "m3": "hit"}),
    ]


def test_agree_reads_the_calls_file_as_drawn_once_filled_in_place_whatever_a_defect_is_named(
    kit: Kit, roots: Roots, capsys: pytest.CaptureFixture[str]
) -> None:
    kit.item(W1, [kit.defect("D 1")])
    for run in RUNS:
        kit.reply(run, W1, {"D 1": "hit"})
    imported(kit)
    assert prep() == cli.Exit.OK
    by_hand(roots, "m1", W1, {"D 1": "hit"})
    by_hand(roots, "m2", W1, {"D 1": "miss"})
    assert draw(("m1", "m2")) == cli.Exit.OK
    calls = calibration_dir(roots) / "calls.toml"
    filled = calls.read_text(encoding="utf-8").replace('grade = ""', 'grade = "hit"').replace('why = ""', 'why = "x"')
    calls.write_text(filled, encoding="utf-8")

    found = report(capsys, "match", "agree", "m", "q1")

    assert [(grade["defect"], grade["call"]["grade"]) for grade in found["grades"]] == [("D 1", "hit")] * 2


def test_agree_compares_a_matcher_only_on_the_bundles_it_holds_a_verdict_on(
    graded_three: Roots, capsys: pytest.CaptureFixture[str]
) -> None:
    assert draw(("m2", "m3")) == cli.Exit.OK
    call(graded_three, {spot: ("hit", "names it") for spot in drawn(graded_three)})
    by_hand(graded_three, "m4", W2, {"D1": "miss"})

    found = report(capsys, "match", "agree", "m", "q1")

    with_m4 = agreement_with(found, "m4")
    assert (with_m4["bundles"], with_m4["compared"], with_m4["hit_agreed"]) == (1, 2, 0)
    assert [grade["matchers"]["m4"] for grade in found["grades"]] == [None] * 4 + ["miss"] * 2


def test_agree_reports_the_strict_split_apart_from_the_defects_a_strict_score_leaves_out(
    kit: Kit, roots: Roots, capsys: pytest.CaptureFixture[str]
) -> None:
    kit.item(W1, [kit.defect("D1"), kit.defect("D2", ambiguous=True)])
    for run in RUNS:
        kit.reply(run, W1, {"D1": "hit", "D2": "hit"})
    imported(kit)
    assert prep() == cli.Exit.OK
    by_hand(roots, "m1", W1, {"D1": "hit", "D2": "hit"})
    by_hand(roots, "m2", W1, {"D1": "partial", "D2": "partial"})
    assert draw(("m1", "m2")) == cli.Exit.OK
    call(roots, {spot: ("hit" if spot.endswith("D1") else "miss", "as read") for spot in drawn(roots)})

    found = report(capsys, "match", "agree", "m", "q1")

    assert {grade["defect"]: grade["bucket"] for grade in found["grades"]} == {"D1": "strict", "D2": "lenient-only"}
    with_m1, with_m2 = agreement_with(found, "m1"), agreement_with(found, "m2")
    assert (with_m1["compared"], with_m1["hit_agreed"], with_m1["strict"]) == (4, 2, {"compared": 2, "hit_agreed": 2})
    assert (with_m2["compared"], with_m2["hit_agreed"], with_m2["strict"]) == (4, 2, {"compared": 2, "hit_agreed": 0})


@pytest.mark.parametrize(
    ("calls", "named"),
    [
        ("undrawn", "call-undrawn"),
        ("no reason", "why-missing"),
    ],
)
def test_agree_refuses_calls_the_draw_does_not_fit(
    graded_three: Roots, capsys: pytest.CaptureFixture[str], calls: str, named: str
) -> None:
    assert draw(("m1", "m2")) == cli.Exit.OK
    spots = {spot: ("hit", "names it") for spot in drawn(graded_three)}
    if calls == "undrawn":
        spots[f"{W2} X D1"] = ("miss", "nothing reaches it")
    else:
        spots[next(iter(spots))] = ("hit", " ")
    call(graded_three, spots)
    capsys.readouterr()

    assert bench("match", "agree", "m", "q1") == cli.Exit.FOUND

    assert f": {named}: " in capsys.readouterr().out


@pytest.mark.parametrize(
    ("table", "reason"),
    [
        ({"grade": "hitt", "why": "x"}, "'hitt' is not one of hit, partial, miss"),
        ({"grade": "hit", "why": "x", "note": "x"}, "unknown key"),
    ],
)
def test_agree_refuses_a_calls_file_that_does_not_parse(
    graded_three: Roots, capsys: pytest.CaptureFixture[str], table: dict[str, str], reason: str
) -> None:
    assert draw(("m1", "m2")) == cli.Exit.OK
    first = drawn(graded_three)[0]
    lines = "".join(f"{field} = {json.dumps(value)}\n" for field, value in table.items())
    (calibration_dir(graded_three) / "calls.toml").write_text(f"{header(first)}\n{lines}", encoding="utf-8")
    capsys.readouterr()

    assert bench("match", "agree", "m", "q1") == cli.Exit.FOUND

    assert reason in capsys.readouterr().out


def test_draw_never_writes_over_a_calibration(graded_three: Roots) -> None:
    assert draw(("m1", "m2")) == cli.Exit.OK
    call(graded_three, {spot: ("hit", "names it") for spot in drawn(graded_three)})
    before = files_under(calibration_dir(graded_three))

    assert draw(("m2", "m3")) == cli.Exit.REFUSED

    assert files_under(calibration_dir(graded_three)) == before


@pytest.mark.parametrize(
    ("splits", "by"),
    [
        ((("m1", "m1"),), "maintainer"),
        ((("m1", "nobody"),), "maintainer"),
        ((("m1", "m2"), ("m1", "m2")), "maintainer"),
        ((("m1", "m2"),), "m3"),
        ((("m1", "m2"),), "../out"),
    ],
)
def test_draw_refuses_a_split_or_a_person_that_cannot_be_one(
    graded_three: Roots, splits: tuple[tuple[str, str], ...], by: str
) -> None:
    assert draw(*splits, by=by) == cli.Exit.USAGE

    assert not (graded_three.round() / "calibrations").exists()


def test_draw_refuses_a_split_whose_matcher_has_not_graded_every_bundle(graded_three: Roots) -> None:
    graded_three.verdict("m3", W2).unlink()

    assert draw(("m2", "m3")) == cli.Exit.FOUND

    assert not (graded_three.round() / "calibrations").exists()


def test_draw_writes_nothing_when_no_split_falls_apart_on_hit_or_not(graded_three: Roots) -> None:
    for key in (W1, W2):
        by_hand(graded_three, "m4", key, {"D1": "hit", "D2": "partial"})

    assert draw(("m1", "m4")) == cli.Exit.FOUND

    assert not (graded_three.round() / "calibrations").exists()


def test_draw_warns_under_its_own_name_where_git_cannot_tell_this_tools_commit(
    graded_three: Roots, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def no_git(_directory: Path) -> str | None:
        raise proc.ProcError("git: cannot start: planted")

    monkeypatch.setattr(git, "head_commit", no_git)

    with caplog.at_level(logging.WARNING):
        assert draw(("m1", "m2")) == cli.Exit.OK

    assert "match draw: this tool's commit is not recorded: git: cannot start: planted" in caplog.text


def test_a_calibration_changes_nothing_the_rounds_other_commands_read(
    graded_three: Roots, capsys: pytest.CaptureFixture[str]
) -> None:
    before = report(capsys, "match", "check", "m")
    assert draw(("m1", "m2")) == cli.Exit.OK
    call(graded_three, {spot: ("hit", "names it") for spot in drawn(graded_three)})

    assert report(capsys, "match", "check", "m") == before


W3 = "widgets-3"
HITS: dict[str, tuple[str, ...]] = {W2: ("D1", "D2"), W3: ("D1",)}
"""In `paired`, the grades its pair both graded `hit`, by item key: 6, over both sides."""
LESS: dict[str, tuple[str, ...]] = {W1: ("D1", "D2"), W2: ("D3",), W3: ("D3",)}
"""In `paired`, the grades its pair both graded less than a hit: 8, over both sides."""
SPLIT: dict[str, tuple[str, ...]] = {W1: ("D3",), W3: ("D2",)}
"""In `paired`, the grades its pair fall apart on, hit or not: 4, over both sides."""


@pytest.fixture
def paired(kit: Kit, roots: Roots) -> Roots:
    """Round `m` over three items of D1, D2 and D3, every side of a bundle graded alike by its pair `m1` and `m2`:

    - widgets-1: D1 miss and partial, D2 miss and miss; D3 hit and partial.
    - widgets-2: D1 and D2 hit and hit; D3 partial and partial.
    - widgets-3: D1 hit and hit; D2 partial and hit; D3 miss and miss.

    So `HITS`, `LESS` and `SPLIT` hold its grades, and in the round's order the two halves interleave."""
    defects = ("D1", "D2", "D3")
    for key in (W1, W2, W3):
        kit.item(key, [kit.defect(defect) for defect in defects])
        for run in RUNS:
            kit.reply(run, key, dict.fromkeys(defects, "hit"))
    imported(kit)
    assert prep() == cli.Exit.OK
    planted = {
        "m1": {W1: ("miss", "miss", "hit"), W2: ("hit", "hit", "partial"), W3: ("hit", "partial", "miss")},
        "m2": {W1: ("partial", "miss", "partial"), W2: ("hit", "hit", "partial"), W3: ("hit", "hit", "miss")},
    }
    for matcher, by_key in planted.items():
        for key, grades in by_key.items():
            by_hand(roots, matcher, key, dict(zip(defects, grades, strict=True)))
            edit_json(roots.verdict(matcher, key), _noted)
    return roots


def draw_sample(size: str, *flags: str, calibration: str = "q1") -> int:
    return bench("match", "draw", "m", calibration, "--by", "maintainer", "--sample", size, *flags)


def in_round_order(roots: Roots, *held: dict[str, tuple[str, ...]]) -> list[str]:
    """Every grade `held` names, by item key and defect id, on each side, in the round's order."""
    return [
        f"{key} {side['side']} {defect['id']}"
        for key in (W1, W2, W3)
        for side in roots.bundle(key)["sides"]
        for defect in roots.bundle(key)["defects"]
        if any(defect["id"] in grades.get(key, ()) for grades in held)
    ]


def test_a_sample_draws_half_from_grades_the_pair_both_graded_hit_and_half_from_those_both_graded_less(
    paired: Roots,
) -> None:
    assert draw_sample("6", "--seed", "1") == cli.Exit.OK

    found = set(drawn(paired))
    held = [found & set(in_round_order(paired, grades)) for grades in (HITS, LESS, SPLIT)]
    assert [len(grades) for grades in held] == [3, 3, 0]


def test_a_sample_records_its_pair_size_and_seed_in_place_of_splits(paired: Roots) -> None:
    assert draw_sample("6", "--seed", "1") == cli.Exit.OK

    value = json.loads((calibration_dir(paired) / "calibration.json").read_text(encoding="utf-8"))
    assert value["sample"] == {"matchers": ["m1", "m2"], "size": 6, "seed": 1}
    assert "splits" not in value


def test_the_same_seed_draws_the_same_grades_and_other_seeds_draw_others(paired: Roots) -> None:
    seeds = ("1", "2", "3")
    for seed in seeds:
        assert draw_sample("6", "--seed", seed, calibration=f"s{seed}") == cli.Exit.OK
    assert draw_sample("6", "--seed", "1", calibration="again") == cli.Exit.OK

    assert drawn(paired, "again") == drawn(paired, "s1")
    assert len({tuple(drawn(paired, f"s{seed}")) for seed in seeds}) > 1


def test_a_half_too_short_gives_all_it_has_and_the_other_half_does_not_make_up_for_it(paired: Roots) -> None:
    assert draw_sample("14", "--seed", "1") == cli.Exit.OK

    found = set(drawn(paired))
    assert [len(found & set(in_round_order(paired, grades))) for grades in (HITS, LESS)] == [6, 7]


def test_a_short_draw_warns_with_how_many_of_those_asked_it_drew_and_names_no_half(
    paired: Roots, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        assert draw_sample("14", "--seed", "1") == cli.Exit.OK

    logged = "\n".join(caplog.messages)
    assert "drew 13 of the 14 asked" in logged
    # The halves' counts: 6 hits held and drawn, 8 others held and 7 drawn.
    assert {"6", "7", "8"}.isdisjoint(re.findall(r"\b\d+\b", logged))
    assert "hit" not in logged


def test_a_sample_is_listed_in_the_rounds_order_never_by_half(paired: Roots) -> None:
    assert draw_sample("16", "--seed", "1") == cli.Exit.OK

    expected = in_round_order(paired, HITS, LESS)
    assert drawn(paired) == expected
    calls = tomllib.loads((calibration_dir(paired) / "calls.toml").read_text(encoding="utf-8"))
    assert [f"{key} {side} {defect}" for key in calls for side in calls[key] for defect in calls[key][side]] == expected
    sheet = (calibration_dir(paired) / "sheet.md").read_text(encoding="utf-8")
    sections = [line for line in sheet.splitlines() if line.startswith("## ")]
    assert sections == list(dict.fromkeys(f"## {key}, side {side}" for key, side, _ in map(str.split, expected)))


def test_a_samples_sheet_and_calls_file_hold_no_grade_no_matchers_words_no_run_and_never_say_how_it_was_drawn(
    paired: Roots,
) -> None:
    assert draw_sample("6", "--seed", "1") == cli.Exit.OK

    written = files_under(calibration_dir(paired))
    assert [name for name, content in written.items() for word in (NOTE, *RUNS) if word.encode() in content] == []
    calls = written["calls.toml"].decode()
    tables = tomllib.loads(calls)
    assert {
        (entry["grade"], entry["why"])
        for sides in tables.values()
        for defects in sides.values()
        for entry in defects.values()
    } == {("", "")}
    opening = written["sheet.md"].decode().split("\n\n")[1]
    assert "a seeded sample" in opening
    told = ("m1", "m2", "agreed", "agree on", "half", "hit or not")
    assert [
        (name, word) for name, text in (("sheet", opening), ("calls", calls)) for word in told if word in text
    ] == []


def test_agree_compares_the_calls_on_a_sample_with_every_matcher_of_the_round(
    paired: Roots, capsys: pytest.CaptureFixture[str]
) -> None:
    assert draw_sample("6", "--seed", "1") == cli.Exit.OK
    call(paired, {spot: ("hit", "names it") for spot in drawn(paired)})

    found = report(capsys, "match", "agree", "m", "q1")
    assert bench("match", "agree", "m", "q1") == cli.Exit.OK

    assert "sampled with seed 1 from the grades m1 and m2 agree on" in capsys.readouterr().out
    assert found["sample"] == {"matchers": ["m1", "m2"], "size": 6, "seed": 1}
    assert [(entry["matchers"][1], entry["compared"], entry["hit_agreed"]) for entry in found["agreements"]] == [
        ("m1", 6, 3),
        ("m2", 6, 3),
    ]


@pytest.mark.parametrize(
    "flags",
    [("--sample", "5", "--seed", "1"), ("--sample", "6"), ("--split", "m1", "m2", "--seed", "1")],
    ids=["odd", "no-seed", "seeded-split"],
)
def test_draw_refuses_an_odd_sample_a_sample_with_no_seed_and_a_seed_with_no_sample(
    paired: Roots, flags: tuple[str, ...]
) -> None:
    assert bench("match", "draw", "m", "q1", "--by", "maintainer", *flags) == cli.Exit.USAGE

    assert not (paired.round() / "calibrations").exists()


@pytest.mark.parametrize(
    "flags",
    [("--split", "m1", "m2", "--sample", "6", "--seed", "1"), ("--seed", "1"), ("--sample", "0", "--seed", "1")],
    ids=["both", "neither", "zero"],
)
def test_draw_takes_a_split_or_a_sample_of_one_or_more_exactly_one_way(paired: Roots, flags: tuple[str, ...]) -> None:
    with pytest.raises(SystemExit) as exited:
        bench("match", "draw", "m", "q1", "--by", "maintainer", *flags)

    assert exited.value.code == cli.Exit.USAGE
    assert not (paired.round() / "calibrations").exists()


def test_draw_refuses_a_sample_while_a_matcher_of_the_pair_has_not_graded_every_bundle(paired: Roots) -> None:
    paired.verdict("m2", W3).unlink()

    assert draw_sample("6", "--seed", "1") == cli.Exit.FOUND

    assert not (paired.round() / "calibrations").exists()


def test_draw_writes_no_sample_when_the_pair_read_no_grade_alike(paired: Roots) -> None:
    for key in (W1, W2, W3):
        by_hand(paired, "m1", key, dict.fromkeys(("D1", "D2", "D3"), "hit"))
        by_hand(paired, "m2", key, dict.fromkeys(("D1", "D2", "D3"), "partial"))

    assert draw_sample("6", "--seed", "1") == cli.Exit.FOUND

    assert not (paired.round() / "calibrations").exists()
