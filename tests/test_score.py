"""`bench score` and `bench compare`: each defect counted in its bucket, outcomes that are not scored, the paired
statistics, and the rule that a comparison reads one round. Every run here is synthetic (see `support.py`)."""

import json
import logging
import shutil
from pathlib import Path
from typing import Any

import pytest

from replay_bench import cli

from support import Kit, bench, edit_json

SIGN_TEST_ITEMS = 13
"""Items 0 to 10 hit by A only, 11 by B only, 12 by both: a sign test over 11 against 1."""


def imported(kit: Kit, *runs: tuple[str, str], step_bound: int | None = None) -> None:
    """Import the kit as set `first`, then each (run, round) of it."""
    assert bench("sets", "import", "verifier-replay", kit.path, "first") == cli.Exit.OK
    bound = ["--step-bound", str(step_bound)] if step_bound else []
    for run, round_id in runs:
        source = kit.path / "runs" / run
        assert bench("runs", "import", source, run, "--set", "first", "--round", round_id, *bound) == cli.Exit.OK


def report(capsys: pytest.CaptureFixture[str], *argv: str) -> dict[str, Any]:
    capsys.readouterr()
    assert bench(*argv, "--json") == cli.Exit.OK
    return json.loads(capsys.readouterr().out)


def counts(tally: dict[str, Any]) -> tuple[int, int, int]:
    return tally["n"], tally["hit"], tally["partial"]


def lines(capsys: pytest.CaptureFixture[str], *argv: str) -> list[str]:
    capsys.readouterr()
    assert bench(*argv) == cli.Exit.OK
    return capsys.readouterr().out.splitlines()


@pytest.fixture
def planted(kit: Kit, data_root: Path) -> Kit:
    """Runs `a` and `b` graded in round 1 on the sign test's planted items."""
    for number in range(SIGN_TEST_ITEMS):
        key = f"widgets-{number}"
        kit.item(key, [kit.defect("D1")])
        kit.reply("a", key, {"D1": "hit" if number != 11 else "miss"})
        kit.reply("b", key, {"D1": "hit" if number >= 11 else "miss"})
    imported(kit, ("a", "1"), ("b", "1"))
    return kit


def test_each_defect_counts_in_the_bucket_its_sets_policy_and_calls_put_it(
    kit: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    kit.item(
        "widgets-1",
        [
            kit.defect("D1"),
            kit.defect("D2", ambiguous=True),
            kit.defect("D3", origin="pre-existing"),
            kit.defect("D4", ambiguous=True),
            kit.defect("D5", ambiguous=True),
        ],
        calls={"D4": "drop", "D5": "keep"},
    )
    kit.reply("gpt", "widgets-1", {"D1": "hit", "D2": "partial", "D3": "hit", "D4": "hit", "D5": "miss"})
    imported(kit, ("gpt", "6"))

    score = report(capsys, "score", "gpt")["sets"][0]["score"]

    assert counts(score["strict"]["total"]) == (2, 1, 0)
    assert counts(score["lenient"]["total"]) == (3, 1, 1)
    assert score["buckets"]["pre-existing"] == {"n": 1, "hit": 1, "partial": 0}
    assert score["buckets"]["called-off"] == {"n": 1, "hit": 1, "partial": 0}


@pytest.mark.parametrize("outcome", ["timeout", "contaminated"])
def test_an_unscored_item_is_left_out_of_recall_and_listed_by_its_outcome(
    kit: Kit, data_root: Path, capsys: pytest.CaptureFixture[str], outcome: str
) -> None:
    for key in ("widgets-1", "widgets-2"):
        kit.item(key, [kit.defect("D1")])
    kit.reply("gpt", "widgets-1", {"D1": "hit"})
    kit.unscored("gpt", "widgets-2", outcome)
    imported(kit, ("gpt", "6"))

    score = report(capsys, "score", "gpt")["sets"][0]["score"]
    printed = lines(capsys, "score", "gpt")

    assert (score["items"], score["scored"], score["strict"]["total"]["n"]) == (2, 1, 1)
    assert score["outcomes"] == {"ok": ["widgets-1"], outcome: ["widgets-2"]}
    assert f"  outcomes: ok 1; {outcome} 1 (widgets-2)" in printed


def test_what_an_unscored_item_spent_still_counts_in_the_cost(
    kit: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for key in ("widgets-1", "widgets-2"):
        kit.item(key, [kit.defect("D1")])
    kit.reply("gpt", "widgets-1", {"D1": "hit"})
    kit.unscored("gpt", "widgets-2", "timeout")
    imported(kit, ("gpt", "6"))

    assert report(capsys, "score", "gpt")["sets"][0]["score"]["cost"]["booked_usd"] == pytest.approx(0.75)


def test_compare_gives_the_exact_sign_test_of_a_planted_pair(planted: Kit, capsys: pytest.CaptureFixture[str]) -> None:
    printed = lines(capsys, "compare", "a", "b")

    assert "    items: A higher 11, B higher 1, equal 1; sign test p = 0.0063 (exact, two-sided)" in printed
    assert "    defects hit: by both 1, A only 11, B only 1" in printed


def test_a_compare_of_one_run_a_side_prints_in_full_as_it_always_has(
    kit: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The whole text and JSON of a one-run compare, pinned byte for byte: pooling runs must leave it as it was."""
    kit.item("widgets-1", [kit.defect("D1"), kit.defect("D2", ambiguous=True)])
    kit.reply("a", "widgets-1", {"D1": "hit", "D2": "hit"})
    kit.reply("b", "widgets-1", {"D1": "miss", "D2": "partial"})
    kit.item("widgets-2", [kit.defect("D1")])
    kit.reply("a", "widgets-2", {"D1": "hit"}, list_cost_usd=1.25)
    kit.reply("b", "widgets-2", {"D1": "hit"}, list_cost_usd=0.5)
    kit.item("widgets-3", [kit.defect("D1")])
    kit.reply("a", "widgets-3", {"D1": "hit"})
    kit.unscored("b", "widgets-3", "timeout")
    imported(kit, ("a", "1"), ("b", "1"))

    capsys.readouterr()
    assert bench("compare", "a", "b", "--json") == cli.Exit.OK
    printed_json = capsys.readouterr().out
    content = json.loads(printed_json)["sets"][0]["content_hash"]
    printed = lines(capsys, "compare", "a", "b")

    both_modes = {"defects": 2, "hits_a": 2, "hits_b": 1, "a_higher": 1, "b_higher": 0, "equal": 1, "sign_p": 1.0}
    expected_json = {
        "schema_version": 1,
        "a": "a",
        "b": "b",
        "round": "1",
        "provisional": False,
        "sets": [{"id": "first", "content_hash": content}],
        "paired": ["widgets-1", "widgets-2"],
        "unpaired": [{"key": "widgets-3", "a": "ok", "b": "timeout"}],
        "strict": both_modes | {"interval": [0, 2], "both": 1, "a_only": 1, "b_only": 0},
        "lenient": both_modes | {"defects": 3, "hits_a": 3, "interval": [0, 4], "both": 1, "a_only": 2, "b_only": 0},
        "cost": {
            "a": {"items": 2, "booked_usd": 1.0, "list_usd": 1.25, "list_items": 1},
            "b": {"items": 2, "booked_usd": 1.0, "list_usd": 0.5, "list_items": 1},
        },
        "seed": 1,
        "resamples": 10000,
    }
    assert printed_json == json.dumps(expected_json, indent=2) + "\n"
    assert printed == [
        f"compare a (A) with b (B), round 1; set first, content {content}",
        "  paired: 2 items; not paired: widgets-3 (A ok, B timeout)",
        "  strict, 2 defects: hits A 2, B 1; A less B +1, 95% interval +0 to +2 (10,000 paired bootstrap resamples, "
        "seed 1)",
        "    items: A higher 1, B higher 0, equal 1; sign test p = 1 (exact, two-sided)",
        "    defects hit: by both 1, A only 1, B only 0",
        "  lenient, 3 defects: hits A 3, B 1; A less B +2, 95% interval +0 to +4 (10,000 paired bootstrap resamples, "
        "seed 1)",
        "    items: A higher 1, B higher 0, equal 1; sign test p = 1 (exact, two-sided)",
        "    defects hit: by both 1, A only 2, B only 0",
        "  cost of the paired items, A: booked $1.00, $0.50 per item, $0.50 per strict hit; list $1.25 on the 1 of 2 "
        "items that record it",
        "  cost of the paired items, B: booked $1.00, $0.50 per item, $1.00 per strict hit; list $0.50 on the 1 of 2 "
        "items that record it",
    ]


@pytest.mark.parametrize("outcome", ["timeout", "contaminated"])
def test_an_item_one_run_did_not_score_is_left_out_of_the_pairing_and_its_cost(
    kit: Kit, data_root: Path, capsys: pytest.CaptureFixture[str], outcome: str
) -> None:
    for key in ("widgets-1", "widgets-2"):
        kit.item(key, [kit.defect("D1")])
        kit.reply("a", key, {"D1": "hit"})
    kit.reply("b", "widgets-1", {"D1": "hit"})
    kit.unscored("b", "widgets-2", outcome)
    imported(kit, ("a", "1"), ("b", "1"))

    compared = report(capsys, "compare", "a", "b")

    assert compared["unpaired"] == [{"key": "widgets-2", "a": "ok", "b": outcome}]
    assert (compared["strict"]["a_higher"], compared["strict"]["equal"]) == (0, 1)
    assert (compared["cost"]["a"]["items"], compared["cost"]["b"]["items"]) == (1, 1)


def test_one_seed_gives_one_interval_and_the_report_names_the_seed_it_drew_from(
    planted: Kit, capsys: pytest.CaptureFixture[str]
) -> None:
    first = lines(capsys, "compare", "a", "b", "--seed", "7")
    again = lines(capsys, "compare", "a", "b", "--seed", "7")
    other = lines(capsys, "compare", "a", "b", "--seed", "8")

    assert first == again
    assert any(line.endswith("(10,000 paired bootstrap resamples, seed 8)") for line in other)


def test_compare_refuses_a_round_one_run_was_not_graded_in_naming_that_runs_rounds(
    kit: Kit, data_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    kit.item("widgets-1", [kit.defect("D1")])
    kit.reply("gpt", "widgets-1", {"D1": "hit"})
    kit.reply("other", "widgets-1", {"D1": "miss"})
    imported(kit, ("gpt", "6"), ("gpt", "7"), ("other", "7"))

    with caplog.at_level(logging.ERROR):
        assert bench("compare", "gpt", "other", "--round", "6") == cli.Exit.USAGE

    assert "round 6 holds no grades of run other. Graded: run gpt in 6, 7; run other in 7" in caplog.text
    assert bench("compare", "gpt", "other", "--round", "7") == cli.Exit.OK


def test_runs_that_share_one_round_compare_in_it_unasked(
    kit: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    kit.item("widgets-1", [kit.defect("D1")])
    kit.reply("gpt", "widgets-1", {"D1": "hit"})
    kit.reply("other", "widgets-1", {"D1": "miss"})
    imported(kit, ("gpt", "6"), ("gpt", "7"), ("other", "7"))

    assert report(capsys, "compare", "gpt", "other")["round"] == "7"


def test_score_names_the_rounds_rather_than_choose_one(
    kit: Kit, data_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    kit.item("widgets-1", [kit.defect("D1")])
    kit.reply("gpt", "widgets-1", {"D1": "hit"})
    imported(kit, ("gpt", "6"), ("gpt", "7"))

    with caplog.at_level(logging.ERROR):
        assert bench("score", "gpt") == cli.Exit.USAGE

    assert "rounds 6, 7 each hold grades of the run: name one with --round" in caplog.text
    assert bench("score", "gpt", "--round", "6") == cli.Exit.OK


def test_no_score_is_printed_while_a_scored_item_has_no_grades(
    kit: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for key in ("widgets-1", "widgets-2"):
        kit.item(key, [kit.defect("D1")])
        kit.reply("gpt", key, {"D1": "hit"})
    imported(kit, ("gpt", "6"))
    (data_root / "rounds" / "6" / "matches" / "gpt" / "widgets-2.match.json").unlink()
    capsys.readouterr()

    assert bench("score", "gpt") == cli.Exit.FOUND

    printed = capsys.readouterr().out.splitlines()
    assert printed[0].startswith("run gpt: widgets-2: match-missing: ")
    assert not [line for line in printed if "strict" in line]


def test_a_call_made_since_the_import_moves_the_score_and_the_report_says_so(
    kit: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    kit.item("widgets-1", [kit.defect("D1"), kit.defect("D2", ambiguous=True)])
    kit.reply("gpt", "widgets-1", {"D1": "hit", "D2": "hit"})
    imported(kit, ("gpt", "6"))
    (data_root / "sets" / "first" / "calls.toml").write_text('[widgets-1]\nD2 = "keep"\n', encoding="utf-8")

    scored = report(capsys, "score", "gpt")

    assert scored["sets"][0]["score"]["strict"]["total"]["hit"] == 2
    assert scored["sets"][0]["recorded_hash"] not in (None, scored["sets"][0]["content_hash"])


def test_the_step_bound_counts_the_items_that_took_it(
    kit: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for key, steps in (("widgets-1", 10), ("widgets-2", 4), ("widgets-3", 7)):
        kit.item(key, [kit.defect("D1")])
        kit.reply("gpt", key, {"D1": "hit"}, steps=steps)
    imported(kit, ("gpt", "6"), step_bound=10)

    assert "  steps: median 7, max 10; at the 10-step bound 1/3" in lines(capsys, "score", "gpt")


def test_a_list_cost_recorded_on_some_items_says_how_many(
    kit: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for key in ("widgets-1", "widgets-2"):
        kit.item(key, [kit.defect("D1")])
    kit.reply("gpt", "widgets-1", {"D1": "hit"}, list_cost_usd=1.25)
    kit.reply("gpt", "widgets-2", {"D1": "hit"})
    imported(kit, ("gpt", "6"))

    cost = next(line for line in lines(capsys, "score", "gpt") if line.startswith("  cost: "))

    assert cost.endswith("; list $1.25 on the 1 of 2 items that record it")


def test_a_runs_rulings_are_listed_by_ruling_where_its_items_record_them(
    kit: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rulings = {"widgets-1": "refuted", "widgets-2": "satisfied", "widgets-3": "unchecked", "widgets-4": "satisfied"}
    for key, ruling in rulings.items():
        kit.item(key, [kit.defect("D1")])
        kit.reply("oracle", key, {"D1": "hit" if ruling == "refuted" else "miss"}, ruling=ruling)
    imported(kit, ("oracle", "1"))

    printed = lines(capsys, "score", "oracle")
    scored = report(capsys, "score", "oracle")["sets"][0]["score"]

    assert "  rulings: satisfied 2 (widgets-2, widgets-4); refuted 1 (widgets-1); unchecked 1 (widgets-3)" in printed
    assert scored["rulings"] == {
        "satisfied": ["widgets-2", "widgets-4"],
        "refuted": ["widgets-1"],
        "unchecked": ["widgets-3"],
    }


def test_a_run_whose_items_record_no_ruling_prints_no_rulings(
    kit: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    kit.item("widgets-1", [kit.defect("D1")])
    kit.reply("gpt", "widgets-1", {"D1": "hit"})
    imported(kit, ("gpt", "6"))

    assert [line for line in lines(capsys, "score", "gpt") if "rulings" in line] == []
    assert "rulings" not in report(capsys, "score", "gpt")["sets"][0]["score"]


def test_a_run_on_two_sets_is_scored_on_each_and_pooled(
    kit: Kit, second_kit: Path, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    kit.item("widgets-1", [kit.defect("D1")])
    kit.reply("gpt", "widgets-1", {"D1": "hit"})
    imported(kit, ("gpt", "6"))
    assert bench("sets", "import", "2590-replay", second_kit, "second") == cli.Exit.OK
    kit.reply("more", "widgets-31", {"D1": "miss", "D2": "miss", "D3": "miss", "D4": "miss"})
    run, grades = data_root / "runs" / "gpt", data_root / "rounds" / "6" / "matches" / "gpt"
    shutil.copy(kit.path / "runs/more/widgets-31.findings.json", run)
    shutil.copy(kit.path / "runs/more/widgets-31.match.json", grades)
    edit_json(
        run / "manifest.json", lambda manifest: manifest["sets"].append({"id": "second", "content_hash": "0" * 64})
    )

    scored = report(capsys, "score", "gpt")

    assert [entry["id"] for entry in scored["sets"]] == ["first", "second"]
    assert [counts(entry["score"]["strict"]["total"]) for entry in scored["sets"]] == [(1, 1, 0), (1, 0, 0)]
    assert counts(scored["pooled"]["strict"]["total"]) == (2, 1, 0)


def test_compare_will_not_pick_the_sets_of_runs_that_cover_different_ones(
    kit: Kit, data_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    kit.item("widgets-1", [kit.defect("D1")])
    kit.reply("gpt", "widgets-1", {"D1": "hit"})
    imported(kit, ("gpt", "6"))
    assert bench("sets", "import", "verifier-replay", kit.path, "again") == cli.Exit.OK
    assert bench("runs", "import", kit.path / "runs/gpt", "other", "--set", "again", "--round", "6") == cli.Exit.OK

    with caplog.at_level(logging.ERROR):
        assert bench("compare", "gpt", "other") == cli.Exit.USAGE

    assert "the runs cover different sets (run gpt first; run other again)" in caplog.text


def test_score_refuses_a_set_the_run_does_not_cover(
    kit: Kit, second_kit: Path, data_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    kit.item("widgets-1", [kit.defect("D1")])
    kit.reply("gpt", "widgets-1", {"D1": "hit"})
    imported(kit, ("gpt", "6"))
    assert bench("sets", "import", "2590-replay", second_kit, "second") == cli.Exit.OK

    with caplog.at_level(logging.ERROR):
        assert bench("score", "gpt", "--set", "second") == cli.Exit.USAGE

    assert "run gpt does not cover set second: it covers first" in caplog.text


POOLED_HITS = {
    "widgets-1": ({"D1", "D2"}, {"D1"}, {"D1"}, set()),
    "widgets-2": ({"D1"}, {"D1", "D2"}, set(), set()),
    "widgets-3": (set(), set(), {"D1"}, {"D1", "D2"}),
    "widgets-4": ({"D1"}, set(), set(), {"D1"}),
}
"""The defects runs a1, a2, b1 and b2 hit on each item. Summed, A less B is +2, +3, -3 and 0 an item: A higher on two
items, B on one, one equal. Paired run by run (a1 with b1, a2 with b2) A would be higher five times and B three."""

RAN = {
    "arm": "/arms/example.toml",
    "arm_sha256": "a" * 64,
    "role": "reviewer",
    "brief": "briefed",
    "host": "example",
    "opencode": "2.4.2",
    "omh": {"release": "4.9.0"},
    "config_sha256": "c" * 64,
    "agent": "reviewer",
    "model": "example-gateway/model-large#high",
    "system_sha256": "d" * 64,
    "tool_commit": None,
    "started": "2026-11-29",
}
"""The facts a run `bench run` ran records in its manifest."""


def ran(data_root: Path, run: str, step_bound: int = 50, **facts: object) -> None:
    """Make imported run `run` one that `bench run` ran: its manifest records `RAN`, with `facts` in place."""

    def change(manifest: dict[str, Any]) -> None:
        del manifest["imported"]
        manifest |= {"ran": RAN | facts, "step_bound": step_bound}

    edit_json(data_root / "runs" / run / "manifest.json", change)


@pytest.fixture
def pooled(kit: Kit, data_root: Path) -> Kit:
    """Runs a1 and a2, and b1 and b2, graded in round 1 on `POOLED_HITS`'s items, each with two strict defects."""
    runs = ("a1", "a2", "b1", "b2")
    for key, hits in POOLED_HITS.items():
        kit.item(key, [kit.defect("D1"), kit.defect("D2")])
        for run, hit in zip(runs, hits, strict=True):
            kit.reply(run, key, {defect: "hit" if defect in hit else "miss" for defect in ("D1", "D2")})
    imported(kit, *((run, "1") for run in runs))
    return kit


def test_a_pooled_sides_hits_on_an_item_are_summed_and_the_sign_test_and_bootstrap_count_items(
    pooled: Kit, capsys: pytest.CaptureFixture[str]
) -> None:
    strict = report(capsys, "compare", "a1,a2", "b1,b2")["strict"]

    assert (strict["defects"], strict["hits_a"], strict["hits_b"]) == (16, 7, 5)
    assert (strict["a_higher"], strict["b_higher"], strict["equal"], strict["interval"]) == (2, 1, 1, [-7, 10])
    assert (strict["both"], strict["a_only"], strict["b_only"]) == (2, 3, 2)


def test_a_pooled_compare_prints_each_runs_own_strict_total_and_says_the_hits_are_summed(
    pooled: Kit, capsys: pytest.CaptureFixture[str]
) -> None:
    printed = lines(capsys, "compare", "a1,a2", "b1,b2")

    assert [line for line in printed if line.startswith("  run ")] == [
        "  run a1 (A), imported: strict hits 4 of 8",
        "  run a2 (A), imported: strict hits 3 of 8",
        "  run b1 (B), imported: strict hits 2 of 8",
        "  run b2 (B), imported: strict hits 3 of 8",
    ]
    assert any(
        line.startswith("  strict = lenient, 16 defects over 2 runs a side: hits A 7, B 5, summed over the runs; ")
        for line in printed
    )
    assert "    defects hit in any run: by both 2, A only 3, B only 2" in printed
    assert any(
        line.startswith("  cost of the paired items, summed over 2 runs, A: booked $4.00, $0.50 per item, $0.57 per ")
        for line in printed
    )


def test_an_imported_run_pools_beside_a_ran_one_and_each_is_listed_with_its_facts(
    pooled: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ran(data_root, "a2")

    compared = report(capsys, "compare", "a1,a2", "b1,b2")

    assert (compared["a"], compared["b"]) == ("a1,a2", "b1,b2")
    assert compared["runs"]["a"] == [
        {"id": "a1", "made": "imported", "model": None, "system_sha256": None, "strict": {"defects": 8, "hits": 4}},
        {
            "id": "a2",
            "made": "ran",
            "model": "example-gateway/model-large#high",
            "system_sha256": "d" * 64,
            "strict": {"defects": 8, "hits": 3},
        },
    ]
    assert "  run a2 (A), model example-gateway/model-large#high, system dddddddddddd: strict hits 3 of 8" in lines(
        capsys, "compare", "a1,a2", "b1,b2"
    )


def test_runs_on_one_side_that_ran_on_different_configurations_are_refused_naming_each_fact(
    pooled: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ran(data_root, "a1")
    ran(data_root, "a2", model="example-gateway/model-small")
    ran(data_root, "b1")
    ran(data_root, "b2", step_bound=40)
    capsys.readouterr()

    assert bench("compare", "a1,a2", "b1,b2") == cli.Exit.REFUSED

    assert capsys.readouterr().out.splitlines() == [
        "side A: run a2: facts-differ: model: example-gateway/model-small, where run a1 ran "
        "example-gateway/model-large#high",
        "side B: run b2: facts-differ: step bound: 40, where run b1 ran 50",
    ]


def test_an_imported_run_named_first_leaves_the_runs_ran_after_it_held_to_one_configuration(
    kit: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = ("a1", "a2", "a3", "b1", "b2", "b3")
    kit.item("widgets-1", [kit.defect("D1")])
    for run in runs:
        kit.reply(run, "widgets-1", {"D1": "hit"})
    imported(kit, *((run, "1") for run in runs))
    ran(data_root, "a2")
    ran(data_root, "a3", model="example-gateway/model-small")
    capsys.readouterr()

    assert bench("compare", "a1,a2,a3", "b1,b2,b3") == cli.Exit.REFUSED

    assert capsys.readouterr().out.splitlines() == [
        "side A: run a3: facts-differ: model: example-gateway/model-small, where run a2 ran "
        "example-gateway/model-large#high",
    ]


@pytest.mark.parametrize(
    ("a", "b", "logged"),
    [
        ("a1,a2", "b1", "sides A and B name 2 and 1 runs: name as many on each side"),
        ("a1,", "b1,b2", "a side names one run or more, as a comma list with no empty name"),
        ("a1,a1", "b1,b2", "run a1 is named more than once"),
        ("a1,a2", "a2,b1", "run a2 is named more than once"),
        ("a1", "a1", "run a1 is named more than once"),
    ],
    ids=["unequal", "empty-name", "twice-on-one-side", "twice-across-sides", "against-itself"],
)
def test_sides_that_do_not_name_distinct_runs_as_many_a_side_are_a_usage_error(
    pooled: Kit, caplog: pytest.LogCaptureFixture, a: str, b: str, logged: str
) -> None:
    with caplog.at_level(logging.ERROR):
        assert bench("compare", a, b) == cli.Exit.USAGE

    assert logged in caplog.text


def test_an_item_one_pooled_run_did_not_score_is_left_out_of_both_sides(
    kit: Kit, data_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for key in ("widgets-1", "widgets-2"):
        kit.item(key, [kit.defect("D1")])
        for run in ("a1", "b1", "b2"):
            kit.reply(run, key, {"D1": "hit"})
    kit.reply("a2", "widgets-1", {"D1": "hit"})
    kit.unscored("a2", "widgets-2", "timeout")
    imported(kit, *((run, "1") for run in ("a1", "a2", "b1", "b2")))

    compared = report(capsys, "compare", "a1,a2", "b1,b2")

    assert compared["unpaired"] == [{"key": "widgets-2", "a": "ok,timeout", "b": "ok,ok"}]
    assert (compared["strict"]["defects"], compared["strict"]["hits_a"], compared["strict"]["hits_b"]) == (2, 2, 2)
    assert (compared["cost"]["a"]["items"], compared["cost"]["b"]["items"]) == (2, 2)
