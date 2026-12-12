"""`bench match`: blind a round's bundles, grade them headless or by hand, settle and apply the grades, and calibrate
the matchers against a person's calls. It builds the plan `matcher.py` grades.
"""

import argparse
import contextlib
import logging
import secrets
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path, PurePath

from replay_bench import config, matcher, report
from replay_bench.adapters import checkout, claude, proc, store
from replay_bench.cli.common import (
    Commands,
    Ended,
    Exit,
    Found,
    UsageError,
    count,
    covered_sets,
    end,
    load_config,
    named_or_shared,
    policy_of,
    print_report,
    problem_lines,
    refuse,
    tool_commit,
)
from replay_bench.domain import blinding, calibration, checks, matching, policy
from replay_bench.domain import run as run_rules
from replay_bench.domain.checks import Problem
from replay_bench.domain.model import (
    SCORED_OUTCOMES,
    Applied,
    Calibration,
    Findings,
    KitImport,
    Match,
    MatcherRecord,
    RoundManifest,
    RunSet,
    Sample,
    Settlement,
    Spot,
    Verdict,
)
from replay_bench.domain.parse import NAME, NAME_SHAPE, FormatError

log = logging.getLogger(__name__)

DEFAULT_MATCHERS = ("m1", "m2")
"""A round's pair of matchers when `bench match prep` names none: two independent sessions per bundle."""
SEED_BITS = 32
MATCH_CWD = "cwd"
"""Under the match root: the one empty directory every matcher session runs in."""
MATCH_CHECKOUTS = "checkouts"
"""Under the match root: each item's checkout a matcher reads, as `<set>/<key>`."""
SESSION_TIMEOUT_S = 900.0
"""A matcher session's wall clock when `bench match grade` names none: a bundle of many sides on a large tree reads
for minutes."""


def add(commands: Commands) -> None:
    match = commands.add_parser("match", help="grade runs' findings against the answer key, blind, by two matchers")
    match_commands = match.add_subparsers(title="commands", metavar="<command>", required=True)

    prep = match_commands.add_parser(
        "prep",
        help="blind runs' findings into a new round's bundles",
        description="Write rounds/<round>/: one bundle per item, holding its answer key and the scored reply of each "
        "run that covers its set, on a side dealt at random, with every name that would tell a run apart scrubbed out. "
        "Which run each side is goes to the keys root, never into the round. Runs may cover different sets of those "
        "read; each run must cover one. Exit 1 while a run owes an item or a file has problems; exit 3 for a round id "
        "that is taken.",
    )
    prep.add_argument("round", help="the new round's name")
    prep.add_argument("--runs", nargs="+", required=True, metavar="run", help="the runs it grades, each a side")
    sets = prep.add_mutually_exclusive_group()
    sets.add_argument(
        "--set", action="append", default=[], dest="sets", metavar="set", help="a set to grade; repeat for several"
    )
    sets.add_argument("--suite", metavar="suite", help="grade every set of this suite")
    prep.add_argument(
        "--matchers",
        nargs=2,
        default=list(DEFAULT_MATCHERS),
        metavar=("FIRST", "SECOND"),
        help=f"the pair whose agreement makes a grade final (default {' '.join(DEFAULT_MATCHERS)})",
    )
    prep.add_argument("--seed", type=int, help="the sides' seed; default: drawn at random, and kept with the sides")
    prep.set_defaults(handler=_match_prep)

    grade = match_commands.add_parser(
        "grade",
        help="grade a round's bundles with headless Claude Code",
        description="Run one claude -p session for each bundle a matcher has not graded, isolated from this machine's "
        "instructions, plugins and settings, reading only the item's tree. A verdict is kept when it passes every "
        "check; any other session is recorded, and its bundle stays owed. A matcher outside the round's pair grades "
        "only the bundles the pair disputes. No new session starts once the spend reaches the budget. Exit 1 while "
        "any verdict is owed.",
    )
    grade.add_argument("round", help="the round")
    grade.add_argument("--model", required=True, help="the model every session runs on, as claude --model names it")
    grade.add_argument("--budget", required=True, type=_above_zero, metavar="USD", help="the most this command spends")
    grade.add_argument(
        "--matcher",
        action="append",
        default=[],
        dest="matchers",
        metavar="id",
        help="a matcher to grade as; repeat for several (default: the round's pair)",
    )
    grade.add_argument("--jobs", type=count, default=1, metavar="N", help="sessions at once (default 1)")
    grade.add_argument(
        "--pilot",
        type=count,
        metavar="N",
        help="grade only the first N owed bundles, then print what every verdict owed projects to",
    )
    grade.add_argument(
        "--timeout",
        type=_above_zero,
        default=SESSION_TIMEOUT_S,
        metavar="S",
        help=f"each session's wall clock in seconds (default {SESSION_TIMEOUT_S:g})",
    )
    grade.set_defaults(handler=_match_grade)

    owed = match_commands.add_parser(
        "owed",
        help="make the trees of the bundles a matcher owes, and list them, to grade by hand",
        description="Make the tree of every bundle each matcher named owes a verdict on, where bench match grade "
        "makes them, and print one line for each: the bundle, its item's tree and the verdict file to write. A matcher "
        "outside the round's pair owes only the bundles the pair disputes. Exit 3 for a matcher that grades headless.",
    )
    owed.add_argument("round", help="the round")
    owed.add_argument(
        "--matcher",
        action="append",
        default=[],
        dest="matchers",
        metavar="id",
        help="a matcher to list; repeat for several (default: the round's pair)",
    )
    owed.set_defaults(handler=_match_owed)

    check = match_commands.add_parser(
        "check",
        help="check a round's verdicts, and report its matchers' agreement",
        description="Check every verdict against its bundle, and report each matcher, the pair's agreement grade by "
        "grade, and every disputed grade with its settlement. Exit 1 while any file has a problem or a verdict of the "
        "pair is missing.",
    )
    check.add_argument("round", help="the round")
    check.add_argument(
        "--pair", nargs=2, metavar=("FIRST", "SECOND"), help="the two matchers to compare (default: the round's pair)"
    )
    check.add_argument("--json", action="store_true", help="print the report as JSON instead of text")
    check.set_defaults(handler=_match_check)

    adjudicate = match_commands.add_parser(
        "adjudicate",
        help="settle the pair's disputed grades",
        description="Settle each disputed grade the third matcher named by --by gives one of the two disputed grades "
        "for, or, with --call, one disputed grade by a person's call. A settlement keeps one of the two grades. "
        "Settlements of disputes that no longer stand are dropped; with neither --by nor --call, that is all it does.",
    )
    adjudicate.add_argument("round", help="the round")
    adjudicate.add_argument("--by", help="the third matcher, or with --call the person calling it")
    adjudicate.add_argument(
        "--call", nargs=4, metavar=("KEY", "SIDE", "DEFECT", "GRADE"), help="settle this disputed grade with GRADE"
    )
    adjudicate.add_argument("--why", help="the reason for a call; required with --call")
    adjudicate.set_defaults(handler=_match_adjudicate)

    take = match_commands.add_parser(
        "import",
        help="take another round's grades of the runs as a new matcher's verdicts",
        description="Blind the grades another round holds of this round's runs back onto its bundles, as the verdicts "
        "of a new matcher outside the pair, with no record, as if graded by hand. bench match check --pair then "
        "measures a matcher against them. A bundle the other round left a side of ungraded, or whose verdict fails its "
        "checks, is left out and named. Exit 1 when any is left out; exit 3 for a matcher id the round holds.",
    )
    take.add_argument("round", help="the round")
    take.add_argument("--from", required=True, dest="source", metavar="round", help="the round whose grades it takes")
    take.add_argument("--as", required=True, dest="matcher", metavar="id", help="the new matcher's id")
    take.set_defaults(handler=_match_import)

    apply = match_commands.add_parser(
        "apply",
        help="write the round's agreed and settled grades as each run's",
        description="Unblind the round's verdicts and write each run's grades in the round: the pair's grade where "
        "they agree, and the settled one where they disputed it. Exit 1 while a file has a problem, a verdict of the "
        "pair is missing, or a dispute is open. --provisional applies open disputes with the first matcher's grade, "
        "and every score over the round then says it is provisional.",
    )
    apply.add_argument("round", help="the round")
    apply.add_argument("--provisional", action="store_true", help="apply while disputes are open")
    apply.set_defaults(handler=_match_apply)

    draw = match_commands.add_parser(
        "draw",
        help="draw grades of a round for a person to call blind",
        description="Write rounds/<round>/calibrations/<calibration>/: the grades drawn; a sheet that sets out each "
        "one's defect, the findings of its side and its item's tree, and shows no grade any matcher gave; and "
        "calls.toml, for the person --by names to call each one in. --split draws each grade on which a pair falls "
        "apart on hit or not, once however many pairs split it. --sample N draws from the grades the round's pair "
        "agree on, hit or not: N/2 both graded hit and N/2 both graded less, or all a half holds where it holds "
        "fewer; the same seed draws the same grades, and the sheet says only that they are a seeded sample. bench "
        "match agree then compares the calls with every matcher of the round. Exit 1 while a matcher drawn from "
        "lacks a verdict that passes its checks on a bundle, or when no grade is drawn; exit 3 for a calibration id "
        "the round holds.",
    )
    draw.add_argument("round", help="the round")
    draw.add_argument("calibration", help="the new calibration's name")
    draw.add_argument(
        "--by", required=True, metavar="id", help="who calls the grades: an id no matcher of the round holds"
    )
    how = draw.add_mutually_exclusive_group(required=True)
    how.add_argument(
        "--split",
        action="append",
        nargs=2,
        dest="splits",
        metavar=("FIRST", "SECOND"),
        help="two matchers of the round whose grades split on hit or not are drawn; repeat for several pairs",
    )
    how.add_argument(
        "--sample", type=count, metavar="N", help="draw N grades the round's pair agree on, hit or not: N is even"
    )
    draw.add_argument("--seed", type=int, help="the sample's seed: required with --sample")
    draw.set_defaults(handler=_match_draw)

    agree = match_commands.add_parser(
        "agree",
        help="compare a person's calls on a calibration's grades with every matcher of the round",
        description="Check a calibration's calls.toml and, once every grade it drew is called with a reason, report "
        "how far the person agrees with each matcher of the round on those grades: grade for grade, hit or not, hit "
        "or not on the defects a strict score counts, and each grade as each of them gave it. Until then it lists what "
        "is left to call, and shows no grade any matcher gave. Exit 1 while a grade is left to call or a file has a "
        "problem.",
    )
    agree.add_argument("round", help="the round")
    agree.add_argument("calibration", help="the calibration")
    agree.add_argument("--json", action="store_true", help="print the report as JSON instead of text")
    agree.set_defaults(handler=_match_agree)


def _above_zero(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        number = 0.0
    if not number > 0 or number == float("inf"):
        raise argparse.ArgumentTypeError(f"{value!r} is not a number above 0")
    return number


def _round_selection(root: Path, args: argparse.Namespace, runs: Sequence[store.RunReading]) -> store.Selection:
    """The sets a round grades, chosen as `bench score` chooses them. Unlike a score's, they need not all be covered by
    every run: a bundle holds a side for each run that covers its item's set, so a suite's run shares a round with a run
    on one of its sets, and `bench compare --set` reads them there. Each set read needs a run that covers it, and each
    run a set read, or it would have no side in any bundle.

    Raises:
        UsageError: a set no run covers, a run that covers none of the sets read, or runs that cover different sets
            and no set named.
        store.StoreError, FormatError: as `store.select` raises them.
    """
    covered = covered_sets(runs)
    selection = named_or_shared(root, args, covered)
    read = [reading.id for reading in selection.readings]
    if uncovered := [set_id for set_id in read if not any(set_id in ids for ids in covered.values())]:
        raise UsageError(f"no run covers set {', '.join(uncovered)}")
    for run_id, ids in covered.items():
        if not set(ids) & set(read):
            each = ", ".join(read)
            raise UsageError(f"run {run_id} covers none of the sets read ({each}): it covers {', '.join(ids)}")
    return selection


def _match_prep(args: argparse.Namespace) -> int:
    try:
        loaded = _match_config()
        runs = _prep_runs(loaded.data_root, args)
        selection = _round_selection(loaded.data_root, args, runs)
    except (UsageError, store.StoreError) as error:
        log.error("match prep: %s", error)
        return Exit.USAGE
    except Ended as ended:
        return end("match prep", ended)
    except FormatError as error:
        print(error)
        return Exit.FOUND
    found: Found = [*selection.problems, *((f"run {run.id}", problem) for run in runs for problem in run.problems)]
    scored: dict[str, dict[str, Findings]] = {}
    labels = {entry.key: entry.labels for reading in selection.readings for entry in reading.entries}
    covered = covered_sets(runs)
    for reading in selection.readings:
        covering = [run for run in runs if reading.id in covered[run.id]]
        for entry in reading.entries:
            for run in covering:
                if (findings := run.findings.get(entry.key)) is None:
                    missing = Problem(
                        rule="findings-missing", where=entry.key, detail="the run holds no findings: finish it first"
                    )
                    found.append((f"run {run.id}", missing))
                elif findings.outcome in SCORED_OUTCOMES:
                    scored.setdefault(entry.key, {})[run.id] = findings
    if found:
        return refuse(found, f"round {args.round} cannot be prepped")

    seed = args.seed if args.seed is not None else secrets.randbits(SEED_BITS)
    assignment = blinding.assign({key: list(scored.get(key, {})) for key in labels}, seed)
    scrub = blinding.scrub_for(_run_names(runs))
    bundles = [
        blinding.bundle(key, labels[key], {side: scored[key][run_id] for side, run_id in sides.items()}, scrub)
        for key, sides in assignment.sides.items()
    ]
    manifest = RoundManifest(
        runs=tuple(run.id for run in runs),
        sets=tuple(
            RunSet(id=reading.id, content_hash=store.content_hash(reading.path, policy_of(reading)))
            for reading in selection.readings
        ),
        matchers=(args.matchers[0], args.matchers[1]),
        prepped=date.today(),
        tool_commit=tool_commit("match prep"),
    )
    try:
        path = store.prep_round(loaded.data_root, loaded.keys_root, args.round, manifest, bundles, assignment)
    except store.RoundExists as error:
        log.error("match prep: %s", error)
        return Exit.REFUSED
    except store.StoreError as error:
        log.error("match prep: %s", error)
        return Exit.USAGE
    except OSError as error:
        log.error("match prep: round %s could not be written: %s", args.round, error)
        return Exit.FOUND
    first, second = manifest.matchers
    print(f"prepped round {args.round}: {len(bundles)} bundles of runs {', '.join(manifest.runs)}, in {path}")
    if unbundled := [key for key in labels if key not in assignment.sides]:
        print(f"  no bundle of {', '.join(unbundled)}: no run's reply to it is scored")
    print(f"  matchers {first} and {second} grade every bundle; a grade is final where they agree")
    print(f"  headless: bench match grade {args.round} --model <model> --budget <usd>")
    print(f"  by hand: bench match owed {args.round} makes each item's tree and lists the verdicts to write")
    return Exit.OK


def _prep_runs(root: Path, args: argparse.Namespace) -> list[store.RunReading]:
    """The runs `bench match prep` names, read.

    Raises:
        UsageError: a run or a matcher named twice, a name that is not one, or more runs than a bundle has sides.
        store.StoreError, FormatError: as `store.read_run` raises them.
    """
    for name in [*args.runs, *args.matchers]:
        if not NAME.fullmatch(name):
            raise UsageError(f"{name!r} cannot be a run's or a matcher's name: it must be {NAME_SHAPE}")
    if len(set(args.runs)) != len(args.runs):
        raise UsageError(f"a run is named twice: {' '.join(args.runs)}")
    if args.matchers[0] == args.matchers[1]:
        raise UsageError(f"the pair is one matcher twice: {args.matchers[0]}; name two")
    if len(args.runs) > len(blinding.SIDES):
        raise UsageError(f"{len(args.runs)} runs: a bundle has at most {len(blinding.SIDES)} sides")
    return [store.read_run(root, run_id) for run_id in args.runs]


def _run_names(runs: Sequence[store.RunReading]) -> list[str]:
    """Every name that could tell one of `runs` apart in its findings: its id, its host's and its arm's names, the
    model that served it, or the kit run it was imported from."""
    names: list[str] = []
    for run in runs:
        names.append(run.id)
        made = run.manifest.made
        if isinstance(made, KitImport):
            names.append(PurePath(made.source).name)
            continue
        names += [made.host, PurePath(made.arm).stem]
        with contextlib.suppress(config.ConfigError, OSError):  # an arm moved since: its file's name stands for it
            names.append(config.load_arm(Path(made.arm)).name)
        if made.model:
            pinned = made.model.split("#", 1)[0]
            names += [made.model, pinned, pinned.split("/", 1)[-1]]
    return names


def _match_grade(args: argparse.Namespace) -> int:
    try:
        loaded = _match_config()
        reading = store.read_round(loaded.data_root, args.round)
        held = store.hold_round(loaded.data_root, args.round)
    except Ended as ended:
        return end("match grade", ended)
    except store.RoundBusy as busy:
        log.error("match grade: %s", busy)
        return Exit.REFUSED
    except (store.StoreError, OSError) as error:
        log.error("match grade: %s", error)
        return Exit.USAGE
    except FormatError as error:
        print(error)
        return Exit.FOUND
    with held:
        try:
            plan, owed_in_all = _grade_plan(loaded, reading, args)
        except UsageError as error:
            log.error("match grade: %s", error)
            return Exit.USAGE
        except Ended as ended:
            return end("match grade", ended)
        if not plan.owed:
            print(f"round {args.round}: nothing owed by {', '.join(args.matchers or reading.manifest.matchers)}")
            return Exit.OK
        pilot = f" of {owed_in_all}, a pilot of {args.pilot} bundles" if args.pilot is not None else ""
        print(
            f"round {args.round}: {len(plan.owed)}{pilot} verdicts owed, on {plan.model}, budget ${plan.budget_usd:g}"
        )
        done, spent, halted = matcher.grade(plan, lambda graded: print(_graded_line(graded), flush=True))
    outcomes = Counter(graded.attempt.outcome if graded.attempt else "not-run" for graded in done)
    print(
        f"{outcomes['accepted']} accepted, {outcomes['rejected']} rejected, {outcomes['failed']} failed, "
        f"{outcomes['not-run']} not run; spent ${spent:.2f} of ${plan.budget_usd:g}"
        + (f"; stopped: {halted}" if halted else "")
    )
    if args.pilot is not None:
        costs = [
            graded.attempt.cost_usd
            for graded in done
            if graded.attempt and graded.attempt.outcome != "failed" and graded.attempt.cost_usd is not None
        ]
        projected = run_rules.projected_usd(costs, owed_in_all)
        shown = f"${projected:.2f}" if projected is not None else "unknown: no session ended with a verdict"
        print(f"round {args.round}: the {owed_in_all} verdicts owed project to {shown}, from {len(costs)} sessions")
    return Exit.OK if outcomes["accepted"] == len(done) else Exit.FOUND


def _grade_plan(
    loaded: config.Config, reading: store.RoundReading, args: argparse.Namespace
) -> tuple[matcher.Plan, int]:
    """What `bench match grade` runs, checked in the order a refusal costs least, and how many verdicts are owed in
    all: more than the plan runs under `--pilot`, which runs only the first bundles owed.

    Raises:
        UsageError: a matcher's name is not one, or `claude` cannot say its version.
        Ended: a matcher was graded by hand or on another model, prompt or schema (exit 3); the round, its sets or a
            checkout has problems, or its working directory is not empty (exit 1).
    """
    pair = reading.manifest.matchers
    named = _matchers_named(reading, args.matchers)
    try:
        contract = matcher.contract()
        version = claude.version(loaded.claude_env)
    except (OSError, proc.ProcError, claude.ClaudeError) as error:
        raise UsageError(f"{claude.PROGRAM} cannot be run: {error}") from error
    record = MatcherRecord(
        model=args.model, claude=version, prompt_sha256=contract.prompt_sha256, schema_sha256=contract.schema_sha256
    )
    for name in named:
        _refuse_another_matcher(reading, name, record)
    owed_keys = _owed_by(reading, named)
    for name in named:
        if name not in pair:
            print(f"matcher {name} is not one of the pair {', '.join(pair)}: it grades only the bundles they dispute")
    keys = [key for key in reading.bundles if any(key in owed for owed in owed_keys.values())]
    owed_in_all = sum(len(owed) for owed in owed_keys.values())
    if args.pilot is not None:
        keys = keys[: args.pilot]
    if not keys:
        empty = matcher.Plan(
            round=reading.id,
            model=args.model,
            owed=(),
            contract=contract,
            cwd=loaded.match_root,
            env=loaded.claude_env,
            budget_usd=args.budget,
            timeout_s=args.timeout,
            jobs=args.jobs,
        )
        return empty, owed_in_all
    checkouts = _matcher_checkouts(loaded, reading, keys)
    cwd = _matcher_cwd(loaded)
    for name in named:
        if owed_keys[name] and ((held := reading.matchers.get(name)) is None or not held.verdicts):
            store.write_matcher_record(loaded.data_root, reading.id, name, record)
    plan = matcher.Plan(
        round=reading.id,
        model=args.model,
        owed=tuple(
            matcher.Owed(
                matcher=name,
                bundle=reading.bundles[key],
                bundle_file=reading.path / store.BUNDLES / f"{key}{store.BUNDLE_SUFFIX}",
                checkout=checkouts[key],
                files=store.verdict_files(loaded.data_root, reading.id, name, key),
            )
            for key in keys
            for name in named
            if key in owed_keys[name]
        ),
        contract=contract,
        cwd=cwd,
        env=loaded.claude_env,
        budget_usd=args.budget,
        timeout_s=args.timeout,
        jobs=args.jobs,
    )
    return plan, owed_in_all


def _matchers_named(reading: store.RoundReading, asked: Sequence[str]) -> list[str]:
    """The matchers a command over `reading` acts for: `asked`, or else the round's pair.

    Raises:
        UsageError: a name that is not one.
        Ended: the round has problems (exit 1), so what each matcher owes cannot be told.
    """
    if reading.problems:
        raise Ended(
            Exit.FOUND,
            f"round {reading.id} has problems: bench match check {reading.id}",
            problem_lines(reading.problems),
        )
    named = list(dict.fromkeys(asked or reading.manifest.matchers))
    for name in named:
        if not NAME.fullmatch(name):
            raise UsageError(f"{name!r} cannot be a matcher's name: it must be {NAME_SHAPE}")
    return named


def _owed_by(reading: store.RoundReading, named: Sequence[str]) -> dict[str, list[str]]:
    """The bundles each of `named` owes a verdict on, in the round's order: each one it holds no verdict on, and for
    a matcher outside the pair only those of a dispute no settlement decides."""
    pair = reading.manifest.matchers
    _, _, disputes = _round_state(reading)
    open_keys = {dispute.key for dispute in matching.unsettled(disputes, reading.settlements)}
    return {
        name: [
            key
            for key in reading.bundles
            if key not in (held.verdicts if (held := reading.matchers.get(name)) else {})
            and (name in pair or key in open_keys)
        ]
        for name in named
    }


def _match_owed(args: argparse.Namespace) -> int:
    try:
        loaded = _match_config()
        reading = store.read_round(loaded.data_root, args.round)
        held = store.hold_round(loaded.data_root, args.round)
    except Ended as ended:
        return end("match owed", ended)
    except store.RoundBusy as busy:
        log.error("match owed: %s", busy)
        return Exit.REFUSED
    except (store.StoreError, OSError) as error:
        log.error("match owed: %s", error)
        return Exit.USAGE
    except FormatError as error:
        print(error)
        return Exit.FOUND
    with held:
        try:
            named = _matchers_named(reading, args.matchers)
            for name in named:
                _refuse_headless(reading, name)
            owed = _owed_by(reading, named)
            keys = [key for key in reading.bundles if any(key in owes for owes in owed.values())]
            trees = _matcher_checkouts(loaded, reading, keys) if keys else {}
        except UsageError as error:
            log.error("match owed: %s", error)
            return Exit.USAGE
        except Ended as ended:
            return end("match owed", ended)
    pair = reading.manifest.matchers
    print(f"round {reading.id}: write each verdict in the shape of {matcher.SCHEMA}, as {matcher.PROMPT} says")
    for name in named:
        whose = "" if name in pair else f", outside the pair {', '.join(pair)}: only the bundles they dispute"
        print(f"matcher {name} owes {_verdicts_text(len(owed[name]))}{whose}")
        for key in owed[name]:
            bundle = reading.path / store.BUNDLES / f"{key}{store.BUNDLE_SUFFIX}"
            verdict = store.verdict_files(loaded.data_root, reading.id, name, key).verdict
            print(f"  {key}: bundle {bundle}; tree {trees[key]}; verdict {verdict}")
    return Exit.OK


def _verdicts_text(count: int) -> str:
    return "nothing" if count == 0 else f"{count} verdict{'' if count == 1 else 's'}"


def _refuse_headless(reading: store.RoundReading, name: str) -> None:
    """Raise `Ended` (exit 3) where matcher `name` holds a record of `bench match grade`: a verdict written by hand
    beside it would pass for one of its sessions', and a matcher is one configuration. The mirror of
    `_refuse_another_matcher`."""
    held = reading.matchers.get(name)
    if held is None or held.record is None:
        return
    if held.verdicts:
        raise Ended(
            Exit.REFUSED, f"matcher {name} grades headless on {held.record.model}: grade by hand as another matcher id"
        )
    raise Ended(
        Exit.REFUSED,
        f"matcher {name} holds the record of a headless grading that kept no verdict: grade it headless again, or "
        f"remove its {store.MATCHER_FILE} to grade it by hand",
    )


def _refuse_another_matcher(reading: store.RoundReading, name: str, record: MatcherRecord) -> None:
    """Raise `Ended` (exit 3) where matcher `name` holds verdicts this grading would not have given: written by hand,
    or on another model, prompt or schema. A matcher is one configuration, so its agreement means one thing. A
    matcher that holds no verdict yet, whatever its sessions ran on, takes this grading's record: the round's pair is
    fixed, so a first grading on a mistyped model must not retire one of them."""
    held = reading.matchers.get(name)
    if held is None or not held.verdicts:
        return
    if held.record is None:
        raise Ended(Exit.REFUSED, f"matcher {name} holds verdicts written by hand: grade as another matcher id")
    differs = [
        f"{fact}: {getattr(held.record, fact)} then, {getattr(record, fact)} now"
        for fact in ("model", "prompt_sha256", "schema_sha256")
        if getattr(held.record, fact) != getattr(record, fact)
    ]
    if differs:
        raise Ended(
            Exit.REFUSED, f"matcher {name} graded on another configuration: grade as another matcher id", differs
        )
    if held.record.claude != record.claude:
        log.warning("matcher %s: Claude Code %s graded before, %s grades now", name, held.record.claude, record.claude)


def _matcher_checkouts(loaded: config.Config, reading: store.RoundReading, keys: Sequence[str]) -> dict[str, Path]:
    """The checkouts the sessions for `keys` read: each item's tree at `pre_review_head`, from its set's clone."""
    wanted = set(keys)
    items = {
        f"{set_reading.id}/{entry.key}": (store.repo_path(set_reading.path, entry.item), entry.item)
        for set_reading in _round_sets(loaded, reading).readings
        for entry in set_reading.entries
        if entry.key in wanted
    }
    try:
        return matcher.checkouts(items, loaded.match_root / MATCH_CHECKOUTS)
    except (checkout.CheckoutError, proc.ProcError, OSError) as error:
        raise Ended(Exit.FOUND, f"an item's checkout could not be made: {error}") from error


def _round_sets(loaded: config.Config, reading: store.RoundReading) -> store.Selection:
    """The sets round `reading` grades, as they stand. Raises `Ended` (exit 1): they cannot be read, or have
    problems."""
    try:
        selection = store.select(loaded.data_root, sets=[covered.id for covered in reading.manifest.sets])
    except (store.StoreError, FormatError) as error:
        raise Ended(Exit.FOUND, f"round {reading.id}'s sets cannot be read: {error}") from error
    if selection.problems:
        raise Ended(Exit.FOUND, f"round {reading.id}'s sets have problems", problem_lines(selection.problems))
    return selection


def _matcher_cwd(loaded: config.Config) -> Path:
    """The fixed, empty directory every session runs in. Raises `Ended` (exit 3) where it holds anything: a session
    could read it."""
    cwd = loaded.match_root / MATCH_CWD
    cwd.mkdir(parents=True, exist_ok=True)
    if held := sorted(entry.name for entry in cwd.iterdir()):
        raise Ended(Exit.REFUSED, f"{cwd} must be empty, and holds {', '.join(held)}: every session could read it")
    return cwd


def _graded_line(graded: matcher.Graded) -> str:
    where = f"{graded.owed.matcher} {graded.owed.bundle.key}"
    attempt = graded.attempt
    if attempt is None:
        return f"{where}: not run: {graded.detail}"
    cost = f"${attempt.cost_usd:.4f}" if attempt.cost_usd is not None else "cost unknown"
    problems = "".join(f"\n    {problem}" for problem in attempt.problems)
    return f"{where}: {attempt.outcome}, {cost}, {attempt.seconds:.0f}s: {graded.detail}{problems}"


def _match_check(args: argparse.Namespace) -> int:
    try:
        loaded = _match_config()
        reading = store.read_round(loaded.data_root, args.round)
    except Ended as ended:
        return end("match check", ended)
    except store.StoreError as error:
        log.error("match check: %s", error)
        return Exit.USAGE
    except FormatError as error:
        print(error)
        return Exit.FOUND
    pair = reading.manifest.matchers if args.pair is None else (args.pair[0], args.pair[1])
    if pair[0] == pair[1]:
        log.error("match check: --pair names %s twice: name two matchers", pair[0])
        return Exit.USAGE
    if args.pair is not None and (unknown := [name for name in pair if name not in reading.matchers]):
        log.error("match check: round %s holds no verdicts of %s", args.round, ", ".join(unknown))
        return Exit.USAGE
    found, clean, disputes = _round_state(reading)
    agreement = matching.agreement(pair, reading.bundles, clean.get(pair[0], {}), clean.get(pair[1], {}))
    own_pair = pair == reading.manifest.matchers  # settlements decide the round's pair's disputes, and no others
    standing = [entry for entry in reading.settlements if own_pair and not matching.stale([entry], disputes)]
    checked = report.RoundCheck(
        round=reading.id,
        pair=reading.manifest.matchers,
        runs=reading.manifest.runs,
        sets=tuple(covered.id for covered in reading.manifest.sets),
        bundles=len(reading.bundles),
        matchers=tuple(
            report.MatcherSummary(
                id=name,
                record=held.record,
                paired=name in reading.manifest.matchers,
                verdicts=len(held.verdicts),
                attempts=tuple(attempt for attempts in held.attempts.values() for attempt in attempts),
            )
            for name, held in reading.matchers.items()
        ),
        agreement=agreement,
        settlements=tuple(standing),
        unsettled=tuple(matching.unsettled(agreement.disputes, standing)),
        problems=tuple(found),
    )
    print_report(args, report.check_json(checked) if args.json else report.check_lines(checked))
    return Exit.FOUND if found else Exit.OK


def _match_adjudicate(args: argparse.Namespace) -> int:
    try:
        loaded = _match_config()
        reading = store.read_round(loaded.data_root, args.round)
        _, clean, disputes = _round_state(reading)
        standing = [entry for entry in reading.settlements if not matching.stale([entry], disputes)]
        if args.call is not None:
            settled, left = [_call(disputes, args)], []
        elif args.by is not None:
            settled, left = _settle_by_matcher(reading, clean, disputes, standing, args.by)
        else:
            settled, left = [], []
    except UsageError as error:
        log.error("match adjudicate: %s", error)
        return Exit.USAGE
    except Ended as ended:
        return end("match adjudicate", ended)
    except store.StoreError as error:
        log.error("match adjudicate: %s", error)
        return Exit.USAGE
    except FormatError as error:
        print(error)
        return Exit.FOUND
    replaced = {(entry.key, entry.side, entry.defect) for entry in settled}
    kept = [entry for entry in standing if (entry.key, entry.side, entry.defect) not in replaced]
    try:
        store.write_adjudication(loaded.data_root, args.round, [*kept, *settled])
    except OSError as error:
        log.error("match adjudicate: round %s's settlements could not be written: %s", args.round, error)
        return Exit.FOUND
    for entry in settled:
        spot = f"{entry.key} {entry.side} {entry.defect}"
        print(f"settled {spot}: {entry.final} of {' and '.join(entry.grades)}, by {entry.by}")
    for dispute in left:
        print(f"still open {dispute.key} {dispute.side} {dispute.defect}: {' and '.join(dispute.grades)}")
    if dropped := len(reading.settlements) - len(standing):
        print(f"dropped {dropped} settlements of disputes that no longer stand")
    remaining = len(matching.unsettled(disputes, [*kept, *settled]))
    print(f"round {args.round}: {remaining} {'dispute' if remaining == 1 else 'disputes'} open")
    return Exit.OK


def _settle_by_matcher(
    reading: store.RoundReading,
    clean: Mapping[str, Mapping[str, Verdict]],
    disputes: Sequence[matching.Compared],
    standing: Sequence[Settlement],
    by: str,
) -> tuple[list[Settlement], list[matching.Compared]]:
    """Each open dispute settled where matcher `by`'s verdict gives one of its two grades. Raises `UsageError` for a
    matcher of the pair, or one the round holds no verdicts of."""
    if by in reading.manifest.matchers:
        raise UsageError(
            f"{by} is one of the pair whose disputes these are: settle them with a third matcher or --call"
        )
    if by not in reading.matchers:
        raise UsageError(f"round {reading.id} holds no verdicts of {by}: bench match grade {reading.id} --matcher {by}")
    return matching.settle_by_matcher(matching.unsettled(disputes, standing), clean.get(by, {}), by)


def _call(disputes: Sequence[matching.Compared], args: argparse.Namespace) -> Settlement:
    """The person's call `--call` names. Raises `UsageError` for a call with no caller or no reason, on no dispute, or
    with a grade that is neither of the two."""
    key, side, defect, grade = args.call
    if not args.by:
        raise UsageError("a call says who made it: give --by")
    if not args.why:
        raise UsageError("a call says why: give --why")
    dispute = next((entry for entry in disputes if entry.spot == (key, side, defect)), None)
    if dispute is None:
        raise UsageError(f"the pair does not dispute {key} {side} {defect}: bench match check lists what they do")
    if grade not in dispute.grades:
        raise UsageError(f"{grade!r} is neither of the disputed grades, {' and '.join(dispute.grades)}")
    return matching.settle(
        dispute, dispute.grades[dispute.grades.index(grade)], by=args.by, settled_by="call", why=args.why
    )


def _match_import(args: argparse.Namespace) -> int:
    try:
        loaded = _match_config()
        reading = store.read_round(loaded.data_root, args.round)
        assignment = store.read_assignment(loaded.keys_root, args.round)
        if not NAME.fullmatch(args.matcher):
            raise UsageError(f"{args.matcher!r} cannot be a matcher's name: it must be {NAME_SHAPE}")
        if args.matcher in reading.manifest.matchers:
            raise UsageError(f"{args.matcher} is one of the pair, whose verdicts are graded: import as another id")
        grades = {run_id: store.read_grades(loaded.data_root, args.source, run_id) for run_id in reading.manifest.runs}
    except UsageError as error:
        log.error("match import: %s", error)
        return Exit.USAGE
    except Ended as ended:
        return end("match import", ended)
    except store.StoreError as error:
        log.error("match import: %s", error)
        return Exit.USAGE
    except FormatError as error:
        print(error)
        return Exit.FOUND
    found: Found = [
        *reading.problems,
        *(
            ("assignment", problem)
            for problem in checks.check_assignment(reading.bundles, assignment.sides, reading.manifest.runs)
        ),
    ]
    if found:
        return refuse(found, f"round {args.round}'s bundles cannot take grades")
    verdicts, left_out = matching.taken(
        reading.bundles, assignment.sides, {run_id: held.matches for run_id, held in grades.items()}
    )
    unread = [
        (f"round {args.source}, run {run_id}", problem) for run_id, held in grades.items() for problem in held.problems
    ]
    if verdicts:
        try:
            store.write_matcher(loaded.data_root, args.round, args.matcher, verdicts)
        except store.MatcherExists as error:
            log.error("match import: %s", error)
            return Exit.REFUSED
        except OSError as error:
            log.error("match import: matcher %s could not be written: %s", args.matcher, error)
            return Exit.FOUND
    print(
        f"round {args.round}: matcher {args.matcher} holds round {args.source}'s grades on {len(verdicts)} of "
        f"{len(reading.bundles)} bundles"
    )
    if unread or left_out:
        print("\n".join(problem_lines([*unread, *((f"matcher {args.matcher}", problem) for problem in left_out)])))
        return Exit.FOUND
    return Exit.OK


def _match_apply(args: argparse.Namespace) -> int:
    try:
        loaded = _match_config()
        reading = store.read_round(loaded.data_root, args.round)
        assignment = store.read_assignment(loaded.keys_root, args.round)
    except Ended as ended:
        return end("match apply", ended)
    except store.StoreError as error:
        log.error("match apply: %s", error)
        return Exit.USAGE
    except FormatError as error:
        print(error)
        return Exit.FOUND
    found, clean, disputes = _round_state(reading)
    found += [
        ("assignment", problem)
        for problem in checks.check_assignment(reading.bundles, assignment.sides, reading.manifest.runs)
    ]
    if found:
        return refuse(found, f"round {args.round} cannot be applied")
    open_disputes = matching.unsettled(disputes, reading.settlements)
    if open_disputes and not args.provisional:
        first, second = reading.manifest.matchers
        print(
            "\n".join(
                f"{entry.key} {entry.side} {entry.defect}: {first} {entry.grades[0]}, {second} {entry.grades[1]}"
                for entry in open_disputes
            )
        )
        log.error(
            "match apply: %d disputes are open: settle them with bench match adjudicate, or apply with --provisional",
            len(open_disputes),
        )
        return Exit.FOUND
    first, second = (clean[name] for name in reading.manifest.matchers)
    finals = matching.finals_by_side(disputes, reading.settlements)
    grades: dict[str, dict[str, Match]] = {run_id: {} for run_id in reading.manifest.runs}
    for key, bundle in reading.bundles.items():
        for side in bundle.sides:
            grades[assignment.sides[key][side.side]][key] = matching.final_match(
                side,
                matching.side_match(first[key], side.side),
                matching.side_match(second[key], side.side),
                finals.get((key, side.side), {}),
            )
    applied = Applied(
        matchers=reading.manifest.matchers,
        applied=date.today(),
        settled=len(disputes) - len(open_disputes),
        unsettled=len(open_disputes),
    )
    try:
        store.apply_round(loaded.data_root, args.round, grades, applied)
    except OSError as error:
        log.error("match apply: round %s's grades could not be written: %s", args.round, error)
        return Exit.FOUND
    print(
        f"applied round {args.round}: grades of runs {', '.join(reading.manifest.runs)} on {len(reading.bundles)} "
        f"items; {applied.settled} disputed grades settled"
        + (
            f", {applied.unsettled} open and applied with {reading.manifest.matchers[0]}'s grade: PROVISIONAL"
            if applied.provisional
            else ""
        )
    )
    return Exit.OK


def _match_draw(args: argparse.Namespace) -> int:
    try:
        loaded = _match_config()
        reading = store.read_round(loaded.data_root, args.round)
        if store.calibration_path(loaded.data_root, args.round, args.calibration).exists():
            raise Ended(
                Exit.REFUSED, f"round {args.round} holds a calibration {args.calibration} already: draw under a new id"
            )
        held = store.hold_round(loaded.data_root, args.round)
    except Ended as ended:
        return end("match draw", ended)
    except store.RoundBusy as busy:
        log.error("match draw: %s", busy)
        return Exit.REFUSED
    except (store.StoreError, OSError) as error:
        log.error("match draw: %s", error)
        return Exit.USAGE
    except FormatError as error:
        print(error)
        return Exit.FOUND
    with held:
        try:
            drawn, how = _draw(reading, args)
            trees = _matcher_checkouts(loaded, reading, list(dict.fromkeys(key for key, _, _ in drawn.spots)))
        except UsageError as error:
            log.error("match draw: %s", error)
            return Exit.USAGE
        except Ended as ended:
            return end("match draw", ended)
    sheet = report.sheet_text(reading.id, args.calibration, drawn, reading.bundles, trees)
    try:
        path = store.draw_calibration(loaded.data_root, reading.id, args.calibration, drawn, sheet)
    except store.CalibrationExists as error:
        log.error("match draw: %s", error)
        return Exit.REFUSED
    except OSError as error:
        log.error("match draw: calibration %s could not be written: %s", args.calibration, error)
        return Exit.FOUND
    bundles = len({key for key, _, _ in drawn.spots})
    print(
        f"drew calibration {args.calibration} of round {reading.id}: {len(drawn.spots)} grades in {bundles} bundles, "
        f"for {drawn.by} to call"
    )
    print(f"  {how}")
    print(f"  sheet: {path / store.SHEET_FILE}")
    print(f"  calls: {path / store.CALLS_FILE}")
    print(f"  once each grade is called: bench match agree {reading.id} {args.calibration}")
    return Exit.OK


def _draw(reading: store.RoundReading, args: argparse.Namespace) -> tuple[Calibration, str]:
    """The calibration `bench match draw` names, drawn from `reading`'s verdicts, and a line on how it was drawn.

    Raises:
        UsageError: a person, a split or a sample that cannot be one.
        Ended: the round has problems, a matcher drawn from has not graded every bundle cleanly, or no grade is drawn
            (exit 1).
    """
    if reading.problems:
        raise Ended(
            Exit.FOUND,
            f"round {reading.id} has problems: bench match check {reading.id}",
            problem_lines(reading.problems),
        )
    if not NAME.fullmatch(args.by):
        raise UsageError(f"{args.by!r} cannot be a person's id: it must be {NAME_SHAPE}")
    if args.by in reading.matchers:
        raise UsageError(f"{args.by} is a matcher of round {reading.id}: the person calls as an id no matcher holds")
    if args.sample is not None:
        return _draw_sample(reading, args)
    if args.seed is not None:
        raise UsageError("--seed seeds a --sample: a split draws every grade it finds")
    splits = [(first, second) for first, second in args.splits]
    if len(set(splits)) != len(splits):
        raise UsageError("a split is named twice")
    for pair in splits:
        if pair[0] == pair[1]:
            raise UsageError(f"--split names {pair[0]} twice: name two matchers")
        if unknown := [name for name in pair if name not in reading.matchers]:
            raise UsageError(f"round {reading.id} holds no verdicts of {', '.join(unknown)}")
    clean = _graded_whole(reading, [name for pair in splits for name in pair], "a split reads every grade of both")
    found = {pair: calibration.split(pair, reading.bundles, clean[pair[0]], clean[pair[1]]) for pair in splits}
    spots = calibration.drawn(reading.bundles, found.values())
    if not spots:
        raise Ended(Exit.FOUND, "every split agrees on hit or not on every grade: no grade is drawn")
    drawn = Calibration(
        by=args.by, splits=tuple(splits), spots=spots, drawn=date.today(), tool_commit=tool_commit("match draw")
    )
    by_split = "; ".join(f"{' and '.join(pair)} on {len(found[pair])}" for pair in splits)
    return drawn, f"fall apart on hit or not: {by_split}"


def _draw_sample(reading: store.RoundReading, args: argparse.Namespace) -> tuple[Calibration, str]:
    """`_draw` by `--sample`: from the grades the round's pair read alike, half both graded `hit` and half both graded
    less. A half that holds fewer gives all it has, and the other half does not make up for it.

    The person who calls often runs `draw`, so a short draw's warning gives only the total, as the sheet does: which
    half fell short, or by how many, would tell them how many drawn grades the pair graded `hit`."""
    if args.sample % 2:
        raise UsageError(f"--sample {args.sample} is odd: a sample is half hits and half not, so name an even size")
    if args.seed is None:
        raise UsageError("a sample is drawn from a seed, so the same grades can be drawn again: give --seed")
    pair = reading.manifest.matchers
    clean = _graded_whole(reading, list(pair), "a sample reads every grade of the round's pair")
    halves = calibration.agreed(pair, reading.bundles, clean[pair[0]], clean[pair[1]])
    spots = calibration.drawn(reading.bundles, calibration.sample(halves, args.sample // 2, args.seed))
    if not spots:
        raise Ended(Exit.FOUND, f"{pair[0]} and {pair[1]} read no grade alike on hit or not: no grade is drawn")
    if len(spots) < args.sample:
        log.warning(
            "match draw: drew %d of the %d asked: the round's pair read too few grades alike to fill both halves, "
            "and neither half makes up for the other",
            len(spots),
            args.sample,
        )
    drawn = Calibration(
        by=args.by,
        sample=Sample(matchers=pair, size=args.sample, seed=args.seed),
        spots=spots,
        drawn=date.today(),
        tool_commit=tool_commit("match draw"),
    )
    return drawn, f"sampled with seed {args.seed}: {len(spots)} of the {args.sample} asked"


def _graded_whole(reading: store.RoundReading, names: Sequence[str], why: str) -> dict[str, dict[str, Verdict]]:
    """Each matcher's verdicts that pass their checks. Raises `Ended` (exit 1): one of `names` lacks such a verdict on
    a bundle of the round, for the reason `why`."""
    _, clean, _ = _round_state(reading)
    for name in dict.fromkeys(names):
        if ungraded := [key for key in reading.bundles if key not in clean[name]]:
            raise Ended(
                Exit.FOUND,
                f"matcher {name} holds no verdict that passes its checks on {len(ungraded)} of round {reading.id}'s "
                f"bundles: {why}",
                ungraded,
            )
    return clean


def _match_agree(args: argparse.Namespace) -> int:
    try:
        loaded = _match_config()
        reading = store.read_round(loaded.data_root, args.round)
        drawn = store.read_calibration(loaded.data_root, args.round, args.calibration)
    except Ended as ended:
        return end("match agree", ended)
    except store.StoreError as error:
        log.error("match agree: %s", error)
        return Exit.USAGE
    except FormatError as error:
        print(error)
        return Exit.FOUND
    if reading.problems:
        return refuse(list(reading.problems), f"round {reading.id} has problems: bench match check {reading.id}")
    if problems := checks.check_spot_calls(drawn.calibration, drawn.calls, reading.bundles):
        found = [(f"calibration {drawn.id}", problem) for problem in problems]
        return refuse(found, f"calibration {drawn.id}: no matcher's grade is shown until each drawn grade is called")
    try:
        buckets = _spot_buckets(loaded, reading, drawn.calibration.spots)
    except Ended as ended:
        return end("match agree", ended)
    _, clean, _ = _round_state(reading)
    agreements = calibration.compare(drawn.calibration, drawn.calls, reading.bundles, clean)
    calibrated = report.CalibrationReport(
        round=reading.id,
        id=drawn.id,
        calibration=drawn.calibration,
        calls=drawn.calls,
        buckets=buckets,
        agreements=agreements,
    )
    print_report(args, report.calibration_json(calibrated) if args.json else report.calibration_lines(calibrated))
    return Exit.OK


def _spot_buckets(
    loaded: config.Config, reading: store.RoundReading, spots: Sequence[Spot]
) -> dict[Spot, policy.Bucket]:
    """The bucket of each of `spots`' defects under its set's policy and the maintainer's calls, as a score counts it.
    Raises `Ended` (exit 1): the round's sets cannot be read, or no item of them labels a spot's defect."""
    labelled: dict[tuple[str, str], policy.Bucket] = {}
    for set_reading in _round_sets(loaded, reading).readings:
        rules = policy_of(set_reading)
        for entry in set_reading.entries:
            for defect in entry.labels.defects:
                labelled[entry.key, defect.id] = policy.bucket(entry.labels, defect, set_reading.calls, rules)
    if unlabelled := [" ".join(spot) for spot in spots if (spot[0], spot[2]) not in labelled]:
        raise Ended(Exit.FOUND, f"no item of round {reading.id}'s sets labels the defect of a drawn grade", unlabelled)
    return {spot: labelled[spot[0], spot[2]] for spot in spots}


def _round_state(
    reading: store.RoundReading,
) -> tuple[Found, dict[str, dict[str, Verdict]], list[matching.Compared]]:
    """Every problem in a round: its unreadable files, each verdict's problems, each bundle a matcher of its pair has
    not graded, and each settlement that no longer settles a dispute. Beside them, each matcher's verdicts that have
    no problem, and the pair's disputes among those."""
    found: Found = list(reading.problems)
    clean: dict[str, dict[str, Verdict]] = {}
    pair = reading.manifest.matchers
    for name in dict.fromkeys([*pair, *reading.matchers]):
        verdicts = held.verdicts if (held := reading.matchers.get(name)) else {}
        found += [
            (f"matcher {name}", problem)
            for problem in checks.check_verdicts(reading.bundles, verdicts, required=name in pair)
        ]
        clean[name] = {
            key: verdict
            for key, verdict in verdicts.items()
            if key in reading.bundles and not checks.check_verdict(reading.bundles[key], verdict)
        }
    disputes = list(matching.agreement(pair, reading.bundles, clean[pair[0]], clean[pair[1]]).disputes)
    found += [("adjudication", problem) for problem in matching.stale(reading.settlements, disputes)]
    return found, clean, disputes


def _match_config() -> config.Config:
    """The config, for a `bench match` command. Raises `Ended`: an unusable config (exit 2), or a keys root that a
    path a matcher reads could reach (exit 3)."""
    if (loaded := load_config()) is None:
        raise Ended(Exit.USAGE, "the config is unusable")
    keys = loaded.keys_root.resolve()
    for name, root in (("data", loaded.data_root), ("match", loaded.match_root)):
        other = root.resolve()
        if keys.is_relative_to(other) or other.is_relative_to(keys):
            raise Ended(
                Exit.REFUSED,
                f"the keys root {keys} and the {name} root {other} hold one another: a matcher pointed at one could "
                "read which run each side is. Set [roots] keys apart from both",
            )
    return loaded
