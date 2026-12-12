"""`bench score` against the two old kits' own scorers, copied under `old_kits/`, over synthetic kits that hold every
combination of origin, ambiguity, call and fixer source a defect can have, an unparsed reply and an empty one.

The kits' runs import as the old kits laid them out, so each scorer reads the same files: a figure that differs is a
difference between the scorers.
"""

import ast
import io
import itertools
import json
import random
import re
import shutil
import statistics
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import pytest

from replay_bench import cli
from replay_bench.domain.model import CALLS, DEFECT_CLASSES, ORIGINS, SEVERITIES

from old_kits import first_score, second_score
from support import Kit, Repo, bench, write_item, write_json

RUNS = ("a", "b")
MAINTAINER, OMH_QA = "d" * 40, "2" * 40
FIXERS = ((MAINTAINER,), (OMH_QA,), (MAINTAINER, OMH_QA))
DEFECTS_PER_ITEM = 9
UNPARSED, EMPTY = "widgets-6", "widgets-7"
"""Run `a` replied to `UNPARSED` with prose alone, and run `b` to `EMPTY` with no finding."""


def defects(kit: Kit, with_calls: bool) -> list[tuple[dict[str, Any], str | None]]:
    """Every labelled defect the synthetic kits hold, with the maintainer's call on it. A kit without calls holds each
    combination as often as one with calls holds it once per call, so both kits fill the same items."""
    calls = (None, *CALLS) if with_calls else (None,) * (len(CALLS) + 1)
    combinations = itertools.product(ORIGINS, (False, True), calls, FIXERS)
    return [
        (
            kit.defect(
                f"D{number}",
                origin=origin,
                ambiguous=ambiguous,
                fixed_by=[oid[:12] for oid in fixers],
                **{"class": DEFECT_CLASSES[number % len(DEFECT_CLASSES)]},
                severity=SEVERITIES[number % len(SEVERITIES)],
            ),
            call,
        )
        for number, (origin, ambiguous, call, fixers) in enumerate(combinations)
    ]


def items(rows: list[tuple[dict[str, Any], str | None]]) -> dict[str, list[tuple[dict[str, Any], str | None]]]:
    return {
        f"widgets-{number}": rows[start : start + DEFECTS_PER_ITEM]
        for number, start in enumerate(range(0, len(rows), DEFECTS_PER_ITEM))
    }


def labels(kit: Kit, key: str, rows: list[tuple[dict[str, Any], str | None]]) -> dict[str, Any]:
    maintainer = kit.document("labels.json")["commits"][0]
    commits = [maintainer, maintainer | {"oid": OMH_QA, "source": "omh-qa"}]
    return kit.document("labels.json") | {"key": key, "commits": commits, "defects": [row for row, _ in rows]}


def replies(kit: Kit, keys: dict[str, list[tuple[dict[str, Any], str | None]]]) -> None:
    """Each run's reply on each item, graded at random from the run's own seed, with cost and steps that vary."""
    for run in RUNS:
        draw = random.Random(run)
        for number, (key, rows) in enumerate(keys.items()):
            grades = {row["id"]: draw.choice(("hit", "partial", "miss")) for row, _ in rows}
            recorded = {"cost_usd": 0.1 * (number + 1), "steps": 5 + 3 * number}
            if run == "b" and key == EMPTY:
                grades = dict.fromkeys(grades, "miss")
            kit.reply(run, key, grades, **recorded)
            folder = kit.path / "runs" / run
            if (run, key) in (("a", UNPARSED), ("b", EMPTY)):
                reply = {"raw": "Prose, and no findings block."} if key == UNPARSED else {"findings": []}
                write_json(folder / f"{key}.findings.json", reply | recorded)
                cite_nothing(folder / f"{key}.match.json")


def cite_nothing(path: Path) -> None:
    """Grades for a reply that holds no finding id: they cite none, and list no extra."""
    match = json.loads(path.read_text(encoding="utf-8"))
    for grade in match["defects"]:
        grade["findings"] = []
    match["extra"] = []
    path.write_text(json.dumps(match), encoding="utf-8")


@pytest.fixture
def first_kit_runs(kit: Kit) -> Kit:
    """A `verifier-replay` kit holding every defect combination, the calls in its `ambiguous.md`, and two runs."""
    keys = items(defects(kit, with_calls=True))
    for key, rows in keys.items():
        kit.item(key, [row for row, _ in rows], calls={row["id"]: call for row, call in rows if call})
        (kit.path / "items" / key / "labels.json").write_text(json.dumps(labels(kit, key, rows)), encoding="utf-8")
    replies(kit, keys)
    return kit


@pytest.fixture
def second_kit_runs(tmp_path: Path, bare_repo: Repo, kit: Kit) -> Kit:
    """A `2590-replay` kit holding every defect combination, labelled in the read beside it, and two runs."""
    kits = tmp_path / "second-kits"
    read = kits / "2503-w3" / "read"
    shutil.copytree(bare_repo.path, read / "repos" / "widgets.git")
    keys = items(defects(kit, with_calls=False))
    for key, rows in keys.items():
        item = kit.document("item.second-set.json") | {"key": key, "pre_review_head": bare_repo.head}
        item["fetch"]["base"] = bare_repo.base
        write_json(kits / "2590-replay" / "items" / key / "item.json", item)
        write_item(read / "items" / key, item, labels(kit, key, rows))
    second = Kit(kits / "2590-replay", bare_repo, kit.document)
    replies(second, keys)
    return second


def new_score(kind: str, kit: Kit, capsys: pytest.CaptureFixture[str]) -> dict[str, dict[str, Any]]:
    """`bench score --json` of each run, after importing the kit's set and runs."""
    assert bench("sets", "import", kind, kit.path, "parity") == cli.Exit.OK
    scores: dict[str, dict[str, Any]] = {}
    for run in RUNS:
        assert bench("runs", "import", kit.path / "runs" / run, run, "--set", "parity", "--round", "1") == cli.Exit.OK
        capsys.readouterr()
        assert bench("score", run, "--json") == cli.Exit.OK
        scores[run] = json.loads(capsys.readouterr().out)["sets"][0]["score"]
    return scores


def old_first(kit: Kit, run: str, lenient: bool, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The first kit's scorer's printed figures for `run`."""
    monkeypatch.setattr(first_score, "HERE", str(kit.path))
    printed = io.StringIO()
    with redirect_stdout(printed):
        first_score.main(run, lenient)
    text = printed.getvalue()

    def numbers(pattern: str) -> tuple[str, ...]:
        found = re.search(pattern, text)
        assert found, pattern
        return found.groups()

    n, hit, either, items_hit, extras, cost = (
        *numbers(r"scored defects (\d+)"),
        *numbers(r"hit recall (\d+)/"),
        *numbers(r"hit-or-partial (\d+)/"),
        *numbers(r"items with a hit (\d+)/"),
        *numbers(r"; extras (\d+) "),
        *numbers(r"cost \$([\d.]+) total"),
    )
    by = {
        (field, value): (int(hit_), int(total), int(partial))
        for field, value, hit_, total, partial in re.findall(
            r"  (class|severity) (\S+): hit (\d+)/(\d+), partial (\d+)", text
        )
    }
    return {
        "recall": (int(n), int(hit), int(either)),
        "items_with_hit": int(items_hit),
        "extras": int(extras),
        "cost": cost,
        "by": by,
        "pre-existing": ast.literal_eval(numbers(r"pre-existing \(apart\): (\{.*\})")[0]),
    }


def as_first_kit_printed(score: dict[str, Any], mode: str) -> dict[str, Any]:
    """`bench score`'s figures in the shape the first kit's scorer prints them."""
    recall = score[mode]
    total = recall["total"]
    pre = score["buckets"]["pre-existing"]
    return {
        "recall": (total["n"], total["hit"], total["hit"] + total["partial"]),
        "items_with_hit": recall["items_with_hit"],
        "extras": sum(score["extras"].values()),
        "cost": f"{score['cost']['booked_usd']:.2f}",
        "by": {
            (field, value): (tally["hit"], tally["n"], tally["partial"])
            for field, key in (("class", "by_class"), ("severity", "by_severity"))
            for value, tally in recall[key].items()
        },
        "pre-existing": {"hit": pre["hit"], "partial": pre["partial"], "miss": pre["n"] - pre["hit"] - pre["partial"]},
    }


def test_the_first_kits_scorer_and_bench_score_agree_strict_and_lenient(
    first_kit_runs: Kit, data_root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    scores = new_score("verifier-replay", first_kit_runs, capsys)

    for run, mode in itertools.product(RUNS, ("strict", "lenient")):
        old = old_first(first_kit_runs, run, mode == "lenient", monkeypatch)
        assert as_first_kit_printed(scores[run], mode) == old, (run, mode)
    assert covers_every_case(scores, ("strict", "lenient-only", "pre-existing", "called-off"))


def test_the_second_kits_scorer_and_bench_score_agree_on_every_bucket(
    second_kit_runs: Kit, data_root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    scores = new_score("2590-replay", second_kit_runs, capsys)
    monkeypatch.setattr(second_score, "HERE", str(second_kit_runs.path))
    monkeypatch.setattr(second_score, "ITEMS", str(second_kit_runs.path.parent / "2503-w3" / "read" / "items"))
    key = second_score.key_defects()

    for run in RUNS:
        old, new = second_score.score_run(run, key), as_second_kit_scored(scores[run])
        assert new == {name: old[name] for name in new}, run
    assert covers_every_case(scores, ("strict", "lenient-only", "pre-existing", "excluded-fixer"))


def covers_every_case(scores: dict[str, dict[str, Any]], buckets: tuple[str, ...]) -> bool:
    """Whether the runs hit and miss in each bucket the scorer splits on, and hold the unparsed and empty replies."""
    hit_and_missed = all(
        0 < score["buckets"][name]["hit"] < score["buckets"][name]["n"] for score in scores.values() for name in buckets
    )
    return hit_and_missed and scores["a"]["outcomes"]["unparsed"] == [UNPARSED] and scores["b"]["empty"] == [EMPTY]


def as_second_kit_scored(score: dict[str, Any]) -> dict[str, Any]:
    """`bench score`'s figures in the shape the second kit's `score_run` returns them."""

    def tally(value: dict[str, int]) -> dict[str, int]:
        return {"n": value["n"], "hit": value["hit"], "hit_or_partial": value["hit"] + value["partial"]}

    def by(recall: dict[str, Any], name: str) -> dict[str, dict[str, int]]:
        return {value: tally(counted) for value, counted in sorted(recall[name].items())}

    outcomes, buckets = score["outcomes"], score["buckets"]
    extras = {name: count for name, count in score["extras"].items() if count}
    return {
        "strict": tally(score["strict"]["total"]),
        "lenient": tally(score["lenient"]["total"]),
        "pre_existing": tally(buckets["pre-existing"]),
        "qa_only": tally(buckets["excluded-fixer"]),
        "strict_by_class": by(score["strict"], "by_class"),
        "lenient_by_class": by(score["lenient"], "by_class"),
        "strict_by_severity": by(score["strict"], "by_severity"),
        "extras": sum(extras.values()),
        "extras_by_assessment": extras,
        "empty_verdicts": score["empty"],
        "unparsed": outcomes.get("unparsed", []),
        "cost_usd": round(score["cost"]["booked_usd"], 2),
        "steps_p50": statistics.median(score["steps"]),
        "steps_max": max(score["steps"]),
    }
