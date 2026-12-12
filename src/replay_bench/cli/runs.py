"""`bench runs import`: copy an old kit's run, and its grades as one round's."""

import argparse
import logging
from datetime import date
from pathlib import Path

from replay_bench.adapters import legacy, store
from replay_bench.cli.common import Commands, Exit, count, data_root, policy_of, refuse
from replay_bench.domain import checks
from replay_bench.domain.model import RunSet
from replay_bench.domain.parse import FormatError

log = logging.getLogger(__name__)


def add(commands: Commands) -> None:
    runs = commands.add_parser("runs", help="the runs a score reads: import an old kit's")
    runs_commands = runs.add_subparsers(title="commands", metavar="<command>", required=True)
    imports = runs_commands.add_parser(
        "import",
        help="copy an old kit's run, and its grades as one round's",
        description="Copy an old kit's run of a set into runs/<run-id>/, and its match files into "
        "rounds/<round>/matches/<run-id>/ as the run's grades in that round, reading the kit and never writing to it. "
        "A run that is there already is kept when it holds the same findings, so a regrade imported under its base "
        "run's id adds only the round. Other content is refused (exit 3); an item whose files disagree, exit 1.",
    )
    imports.add_argument("source", type=Path, metavar="kit-run-dir", help="the kit's runs/<run>/ directory")
    imports.add_argument("run_id", metavar="run-id", help="the run's name here")
    imports.add_argument("--set", required=True, dest="set_id", metavar="set", help="the set the run covers")
    imports.add_argument("--round", required=True, metavar="round", help="the round its grades become")
    imports.add_argument(
        "--step-bound",
        type=count,
        metavar="N",
        help="the most steps the role could take; score reports the items that took that many",
    )
    imports.set_defaults(handler=_runs_import)


def _runs_import(args: argparse.Namespace) -> int:
    if (root := data_root()) is None:
        return Exit.USAGE
    source: Path = args.source.absolute()
    if not source.is_dir():
        log.error("%s: not a directory", source)
        return Exit.USAGE
    try:
        selection = store.select(root, sets=[args.set_id])
        if selection.problems:
            return refuse(selection.problems, f"set {args.set_id} has problems: bench sets check {args.set_id}")
        reading = selection.readings[0]
        plan = legacy.plan_run(source, reading.keys)
        problems = [
            (f"run {args.run_id}", problem)
            for entry in reading.entries
            for problem in checks.check_graded(
                entry.key, entry.labels, plan.findings.get(entry.key), plan.matches.get(entry.key)
            )
        ]
        if problems:
            return refuse(problems, f"{source} cannot be imported as a run of set {args.set_id}")
        run_set = RunSet(id=reading.id, content_hash=store.content_hash(reading.path, policy_of(reading)))
        imported = store.import_run(
            root, args.run_id, args.round, plan, run_set=run_set, step_bound=args.step_bound, today=date.today()
        )
    except store.StoreError as error:
        log.error("%s", error)
        return Exit.USAGE
    except store.RunExists as error:
        log.error("%s", error)
        return Exit.REFUSED
    except (legacy.SourceError, FormatError, OSError) as error:
        log.error("%s", error)
        return Exit.FOUND
    if imported.run == "created":
        print(f"created run {args.run_id}: {len(plan.findings)} items of set {args.set_id}, from {source}")
    else:
        print(f"unchanged run {args.run_id}: it holds the kit's {len(plan.findings)} findings files, byte for byte")
    print(f"{imported.grades} grades of run {args.run_id} in round {args.round}: {len(plan.matches)} items")
    if left := sorted([*plan.left, *imported.untaken]):
        print(f"left in the kit: {', '.join(left)}")
    return Exit.OK
