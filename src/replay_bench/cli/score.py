"""`bench score` and `bench compare`: a run's recall, and two sides of one run or more item by item, each read in one
round."""

import argparse
import logging
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from replay_bench import report
from replay_bench.adapters import store
from replay_bench.cli.common import (
    Commands,
    Ended,
    Exit,
    Found,
    UsageError,
    covered_sets,
    data_root,
    end,
    named_or_shared,
    policy_of,
    print_report,
    problem_lines,
    refuse,
)
from replay_bench.domain import checks, scoring
from replay_bench.domain import run as run_rules
from replay_bench.domain.model import Applied, RunFacts
from replay_bench.domain.parse import FormatError

log = logging.getLogger(__name__)

BOOTSTRAP_SEED = 1
"""`bench compare`'s seed when none is given. The report prints the seed it drew from."""


def add(commands: Commands) -> None:
    score = commands.add_parser(
        "score",
        help="report a run's recall",
        description="Score a run on the sets it covers, or those named, against its grades in one round: per set, "
        "and pooled over several. Exit 1, printing no score, while any file it reads has a problem.",
    )
    score.add_argument("run", help="the run to score")
    _add_reading(score)
    score.set_defaults(handler=_score)

    compare = commands.add_parser(
        "compare",
        help="compare two runs, or two arms' runs pooled, item by item",
        description="Compare side A with side B item by item, every run graded in one round, on the sets they cover "
        "when they cover the same ones, or on those named: their per-item hit differences with an exact sign test, a "
        "seeded paired bootstrap of the hit difference, the defects each hit, and their cost. A side may pool runs of "
        "one arm as a comma list, as many on each side: a side's hits on an item are summed over its runs, and an "
        "item is paired only where every run scored it. Exit 3 for runs on one side that ran on different "
        "configurations.",
    )
    compare.add_argument("a", metavar="run-a", help="side A: a run, or runs of one arm as a comma list (gpt-1,gpt-2)")
    compare.add_argument("b", metavar="run-b", help="side B: as many runs as side A")
    _add_reading(compare)
    compare.add_argument(
        "--seed", type=int, default=BOOTSTRAP_SEED, metavar="N", help=f"the bootstrap's seed (default {BOOTSTRAP_SEED})"
    )
    compare.set_defaults(handler=_compare)


def _add_reading(command: argparse.ArgumentParser) -> None:
    """The arguments `score` and `compare` share: which sets, which round, and the output form."""
    sets = command.add_mutually_exclusive_group()
    sets.add_argument(
        "--set", action="append", default=[], dest="sets", metavar="set", help="a set to read; repeat for several"
    )
    sets.add_argument("--suite", metavar="suite", help="read every set of this suite")
    command.add_argument(
        "--round", metavar="round", help="the round whose grades to read; needed when the runs share several rounds"
    )
    command.add_argument("--json", action="store_true", help="print the report as JSON instead of text")


def _score(args: argparse.Namespace) -> int:
    if (root := data_root()) is None:
        return Exit.USAGE
    try:
        run = store.read_run(root, args.run)
        round_id = _round(root, [run], args.round)
        selection = _selection(root, args, [run])
        grades = store.read_grades(root, round_id, run.id)
    except (UsageError, store.StoreError) as error:
        log.error("score: %s", error)
        return Exit.USAGE
    except FormatError as error:
        print(error)
        return Exit.FOUND
    items, found = _graded(selection, run, grades)
    if found:
        return refuse(found, f"run {run.id} cannot be scored in round {round_id}")

    bound = run.manifest.step_bound
    recorded = {covered.id: covered.content_hash for covered in run.manifest.sets}
    sets = tuple(
        (_read_set(reading, recorded), scoring.score(items[reading.id], bound)) for reading in selection.readings
    )
    pooled = scoring.score([item for scored in items.values() for item in scored], bound) if len(sets) > 1 else None
    scored = report.RunScore(run=run.id, round=round_id, graded=grades.info.made, sets=sets, pooled=pooled)
    print_report(args, report.score_json(scored) if args.json else report.score_lines(scored))
    return Exit.OK


def _compare(args: argparse.Namespace) -> int:
    if (root := data_root()) is None:
        return Exit.USAGE
    try:
        sides = [[store.read_run(root, run_id) for run_id in side] for side in _sides(args.a, args.b)]
        _check_pooled(sides)
        runs = [run for side in sides for run in side]
        round_id = _round(root, runs, args.round)
        selection = _selection(root, args, runs)
        graded = [store.read_grades(root, round_id, run.id) for run in runs]
    except (UsageError, store.StoreError) as error:
        log.error("compare: %s", error)
        return Exit.USAGE
    except FormatError as error:
        print(error)
        return Exit.FOUND
    except Ended as ended:
        return end("compare", ended)
    joined = [_graded(selection, run, grades) for run, grades in zip(runs, graded, strict=True)]
    if found := [problem for _, problems in joined for problem in problems]:
        return refuse(found, f"runs {args.a} and {args.b} cannot be compared in round {round_id}")

    scored = [[item for each in items.values() for item in each] for items, _ in joined]
    per_side = len(sides[0])
    compared = report.RunComparison(
        a=tuple(map(_side_run, sides[0])),
        b=tuple(map(_side_run, sides[1])),
        round=round_id,
        sets=tuple(_read_set(reading, {}) for reading in selection.readings),
        comparison=scoring.compare(scored[:per_side], scored[per_side:], seed=args.seed),
        provisional=any(isinstance(made := grades.info.made, Applied) and made.provisional for grades in graded),
    )
    print_report(args, report.compare_json(compared) if args.json else report.compare_lines(compared))
    return Exit.OK


def _sides(a: str, b: str) -> tuple[list[str], list[str]]:
    """The runs each side names, as comma lists of one length.

    Raises:
        UsageError: an empty name in a list, sides that name different numbers of runs, or a run named twice.
    """
    side_a, side_b = a.split(","), b.split(",")
    if "" in side_a or "" in side_b:
        raise UsageError(f"{a} against {b}: a side names one run or more, as a comma list with no empty name")
    if len(side_a) != len(side_b):
        raise UsageError(f"sides A and B name {len(side_a)} and {len(side_b)} runs: name as many on each side")
    if twice := [run_id for run_id, times in Counter(side_a + side_b).items() if times > 1]:
        raise UsageError(f"run {', '.join(twice)} is named more than once: name each run once")
    return side_a, side_b


def _check_pooled(sides: Sequence[Sequence[store.RunReading]]) -> None:
    """Raise `Ended` (exit 3), naming each fact, when the runs `bench run` ran on one side differ in what they ran
    on."""
    found = [
        (f"side {side}", problem)
        for side, runs in zip("AB", sides, strict=True)
        for problem in run_rules.pooled_problems([(run.id, run.manifest) for run in runs])
    ]
    if found:
        raise Ended(
            Exit.REFUSED, "a side pools runs of more than one configuration: pool runs of one arm", problem_lines(found)
        )


def _side_run(run: store.RunReading) -> report.SideRun:
    made = run.manifest.made
    return report.SideRun(id=run.id, facts=made if isinstance(made, RunFacts) else None)


def _round(root: Path, runs: Sequence[store.RunReading], asked: str | None) -> str:
    """The one round `runs` are read in: `asked`, which must hold grades of every run, or else the one round that
    holds grades of them all. Never a choice between rounds: grades drift from one round to the next by about as much
    as a comparison decides on.

    Raises:
        UsageError: naming the rounds each run was graded in.
    """
    graded = {run.id: store.run_rounds(root, run.id) for run in runs}
    shared = [round_id for round_id in graded[runs[0].id] if all(round_id in rounds for rounds in graded.values())]
    named = "; ".join(f"run {run_id} in {', '.join(rounds) or 'none'}" for run_id, rounds in graded.items())
    if asked is not None:
        if lacking := [run_id for run_id, rounds in graded.items() if asked not in rounds]:
            raise UsageError(f"round {asked} holds no grades of run {', '.join(lacking)}. Graded: {named}")
        return asked
    if len(shared) == 1:
        return shared[0]
    whose = {1: "the run", 2: "both runs"}.get(len(runs), "every run")
    if not shared:
        raise UsageError(f"no round holds grades of {whose}. Graded: {named}")
    raise UsageError(f"rounds {', '.join(shared)} each hold grades of {whose}: name one with --round")


def _selection(root: Path, args: argparse.Namespace, runs: Sequence[store.RunReading]) -> store.Selection:
    """The sets `args` names, or else the sets the runs cover, when they all cover the same ones. Every set read must
    be one each run covers.

    Raises:
        UsageError: a set a run does not cover, or runs that cover different sets and no set named.
        store.StoreError, FormatError: as `store.select` raises them.
    """
    covered = covered_sets(runs)
    selection = named_or_shared(root, args, covered)
    for run_id, ids in covered.items():
        if outside := [reading.id for reading in selection.readings if reading.id not in ids]:
            raise UsageError(f"run {run_id} does not cover set {', '.join(outside)}: it covers {', '.join(ids)}")
    return selection


def _graded(
    selection: store.Selection, run: store.RunReading, grades: store.GradesReading
) -> tuple[dict[str, list[scoring.ItemScore]], Found]:
    """Run `run`'s items on each set of `selection`, joined to its `grades`; or, while any file read has a problem,
    every problem and no items."""
    found: Found = [
        *selection.problems,
        *((f"run {run.id}", problem) for problem in run.problems),
        *((f"round {grades.round}, run {run.id}", problem) for problem in grades.problems),
    ]
    if found:
        return {}, found
    items: dict[str, list[scoring.ItemScore]] = {}
    for reading in selection.readings:
        set_policy = policy_of(reading)
        items[reading.id] = []
        for entry in reading.entries:
            findings, match = run.findings.get(entry.key), grades.matches.get(entry.key)
            if problems := checks.check_graded(entry.key, entry.labels, findings, match):
                found += [(f"run {run.id}", problem) for problem in problems]
            elif findings is not None:
                items[reading.id].append(
                    scoring.item_score(
                        key=entry.key,
                        labels=entry.labels,
                        calls=reading.calls,
                        set_policy=set_policy,
                        findings=findings,
                        match=match,
                    )
                )
    return ({}, found) if found else (items, [])


def _read_set(reading: store.SetReading, recorded: dict[str, str]) -> report.ReadSet:
    now = store.content_hash(reading.path, policy_of(reading))
    then = recorded.get(reading.id)
    return report.ReadSet(id=reading.id, content_hash=now, recorded_hash=then if then not in (None, now) else None)
