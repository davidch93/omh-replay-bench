"""`bench sets`: import, list and check the answer keys, and import the briefs a set's field quests sent the oracle."""

import argparse
import logging
from collections import Counter
from collections.abc import Callable
from datetime import date
from pathlib import Path

from replay_bench.adapters import fieldstore, git, legacy, proc, store
from replay_bench.cli.common import Commands, Exit, Found, data_root, load_config, problem_lines, refuse
from replay_bench.domain import briefs, policy
from replay_bench.domain.checks import Problem
from replay_bench.domain.model import COMMIT_SOURCES, DEFECT_CLASSES, DETECTABLE_FROM, ORIGINS, SEVERITIES, Defect
from replay_bench.domain.parse import FormatError

log = logging.getLogger(__name__)

type Counted = tuple[Defect, policy.Bucket, bool]
"""One labelled defect, the bucket its set's policy puts it in, and whether the maintainer called it."""

ORACLE = "oracle"
"""The one role whose briefs the field recorded: OMH's agent of that name, and its directory under `briefs/`."""

CENSUS_FIELDS: tuple[tuple[str, tuple[str, ...], Callable[[Defect], str]], ...] = (
    ("class", DEFECT_CLASSES, lambda defect: defect.class_),
    ("severity", SEVERITIES, lambda defect: defect.severity),
    ("detectable_from", DETECTABLE_FROM, lambda defect: defect.detectable_from),
    ("origin", ORIGINS, lambda defect: defect.origin),
)


def add(commands: Commands) -> None:
    sets = commands.add_parser("sets", help="the answer keys: import, list and check them, and import their briefs")
    sets_commands = sets.add_subparsers(title="commands", metavar="<command>", required=True)

    imports = sets_commands.add_parser(
        "import",
        help="copy an old kit's answer key into a set",
        description="Copy an old kit's answer key into sets/<set-id>/ under the data root, reading the kit and never "
        "writing to it. Importing an unchanged kit again writes nothing; a changed one is refused (exit 3).",
    )
    imports.add_argument("kind", choices=legacy.SOURCE_KINDS, metavar="source-kind", help="the kit's shape")
    imports.add_argument("source", type=Path, metavar="source-path", help="the kit's directory")
    imports.add_argument("set_id", metavar="set-id", help="the new set's name")
    imports.set_defaults(handler=_sets_import)

    listing = sets_commands.add_parser("list", help="list the sets and suites under the data root")
    listing.set_defaults(handler=_sets_list)

    check = sets_commands.add_parser(
        "check",
        help="check sets and print their answer keys' counts",
        description="Parse every file of each set, check that each item's pre_review_head and fetch.base are commits "
        "in its bare clone, and print the defect counts under each set's own policy. Exit 1 if anything is wrong.",
    )
    check.add_argument("sets", nargs="*", metavar="set", help="a set to check; several are also checked together")
    check.add_argument("--suite", help="check every set of this suite, and the suite itself")
    check.set_defaults(handler=_sets_check)

    oracle = sets_commands.add_parser(
        "oracle-briefs",
        help="import the brief each item's field quest first sent the oracle",
        description="Search dated field snapshot stores, each an sqlite3 .backup of an OpenCode 2 store, opened "
        "immutable and never written, for each item's earliest oracle dispatch under any of its quests. Write its "
        "brief, verbatim, as briefs/oracle/<set>/<key>.md under the data root, beside briefs.json, which records "
        "where each came from and lists the items with none. Exit 1 when a quest is in no store, or two stores hold "
        "one dispatch with different briefs. Importing the same briefs again writes nothing; different ones are "
        "refused (exit 3).",
    )
    oracle.add_argument("set_id", metavar="set", help="the set whose items' briefs to import")
    oracle.add_argument(
        "--store",
        dest="stores",
        type=Path,
        nargs="+",
        action="extend",
        required=True,
        metavar="path",
        help="a snapshot's opencode.db; give every dated snapshot, so each quest is found",
    )
    oracle.set_defaults(handler=_sets_oracle_briefs)


def _sets_import(args: argparse.Namespace) -> int:
    if (root := data_root()) is None:
        return Exit.USAGE
    source: Path = args.source.absolute()
    if not source.is_dir():
        log.error("%s: not a directory", source)
        return Exit.USAGE
    try:
        plan = legacy.plan(args.kind, source)
        imported = store.import_set(root, args.set_id, plan, date.today())
    except store.StoreError as error:
        log.error("%s", error)
        return Exit.USAGE
    except store.SetExists as error:
        log.error("%s", error)
        return Exit.REFUSED
    except (legacy.SourceError, FormatError, OSError) as error:
        log.error("%s", error)
        return Exit.FOUND
    print(f"{imported.outcome} set {args.set_id}: content {imported.content_hash}")
    if plan.skipped:
        print(f"skipped, holding no labels: {', '.join(plan.skipped)}")
    return Exit.OK


def _sets_list(_args: argparse.Namespace) -> int:
    if (root := data_root()) is None:
        return Exit.USAGE
    ids = store.set_ids(root)
    if not ids:
        print(f"no sets under {root / store.SETS}")
    for set_id in ids:
        reading = store.read_set(root, set_id)
        defects = sum(len(entry.labels.defects) for entry in reading.entries)
        line = f"{set_id}: {len(reading.keys)} items, {defects} defects"
        if reading.info is not None:
            line += f"; {reading.info.provenance.kind}, imported {reading.info.provenance.imported}"
        if reading.problems:
            line += f"; {len(reading.problems)} unreadable files (bench sets check {set_id})"
        print(line)
    for name in store.suite_names(root):
        try:
            print(f"suite {name}: {', '.join(store.read_suite(root, name).sets)}")
        except FormatError as error:
            print(f"suite {name}: unreadable: {error}")
    return Exit.OK


def _sets_check(args: argparse.Namespace) -> int:
    if (root := data_root()) is None:
        return Exit.USAGE
    try:
        selection = store.select(root, sets=args.sets, suite=args.suite)
    except store.StoreError as error:
        log.error("sets check: %s", error)
        return Exit.USAGE
    except FormatError as error:
        print(f"suite {args.suite}: unreadable: {error}")
        return Exit.FOUND

    found: Found = list(selection.problems)
    counted: list[Counted] = []
    try:
        for reading in selection.readings:
            found += [(reading.id, problem) for problem in _commit_problems(reading)]
            rows = _counted(reading)
            counted += rows
            print("\n".join(_set_census(reading, rows)))
    except proc.ProcError as error:
        log.error("%s", error)
        return Exit.FOUND
    if len(selection.readings) > 1:
        title = f"suite {args.suite}" if args.suite else "together"
        items = sum(len(reading.keys) for reading in selection.readings)
        print("\n".join(_census(f"{title}: {len(selection.readings)} sets", items, counted)))
    print("\n".join(problem_lines(found)) if found else "problems: none")
    return Exit.FOUND if found else Exit.OK


def _sets_oracle_briefs(args: argparse.Namespace) -> int:
    if (loaded := load_config()) is None:
        return Exit.USAGE
    stores: list[Path] = [path.absolute() for path in args.stores]
    if missing := [str(path) for path in stores if not path.is_file()]:
        log.error("sets oracle-briefs: not a file: %s", ", ".join(missing))
        return Exit.USAGE
    live = loaded.host.live_store
    if live.is_file() and any(path.samefile(live) for path in stores):
        log.error("sets oracle-briefs: %s is the live OpenCode store: give the dated snapshots of it", live)
        return Exit.REFUSED
    try:
        reading = store.read_set(loaded.data_root, args.set_id)
    except store.StoreError as error:
        log.error("sets oracle-briefs: %s", error)
        return Exit.USAGE
    if reading.problems:
        found = [(reading.id, problem) for problem in reading.problems]
        return refuse(found, f"set {reading.id} has unreadable files: bench sets check {reading.id}")
    items = [entry.item for entry in reading.entries]
    try:
        searched = [fieldstore.search(path, {quest.id for item in items for quest in item.quests}) for path in stores]
        picked = briefs.pick(items, searched, ORACLE)
        if picked.problems:
            found = [(reading.id, problem) for problem in picked.problems]
            return refuse(found, f"set {reading.id}: no brief is imported")
        outcome = store.import_briefs(loaded.data_root, ORACLE, reading.id, picked.record, picked.texts)
    except (fieldstore.NotASnapshot, store.BriefsExist) as error:
        log.error("sets oracle-briefs: %s", error)
        return Exit.REFUSED
    except store.StoreError as error:
        log.error("sets oracle-briefs: %s", error)
        return Exit.USAGE
    except (fieldstore.FieldStoreError, FormatError, OSError) as error:
        log.error("sets oracle-briefs: %s", error)
        return Exit.FOUND
    record = picked.record
    counts = f"{len(record.briefs)} briefs, {len(record.no_dispatch)} items with none"
    print(f"{outcome} {ORACLE} briefs of set {reading.id}: {counts}")
    if record.no_dispatch:
        print(f"no dispatch: {', '.join(record.no_dispatch)}")
    return Exit.OK


def _commit_problems(reading: store.SetReading) -> list[Problem]:
    """Each item whose repo has no bare clone in the set, or whose commits the clone lacks.

    Raises:
        proc.ProcError: git cannot be started, or a lookup ran past its bound.
    """
    problems: list[Problem] = []
    for entry in reading.entries:
        named = {"pre_review_head": entry.item.pre_review_head, "fetch.base": entry.item.fetch_base}
        repo = store.repo_path(reading.path, entry.item)
        try:
            missing = git.missing_commits(repo, named.values())
        except git.NotARepository:
            problems.append(Problem(rule="repo-missing", where=entry.key, detail=f"no bare clone at {repo}"))
            continue
        problems += [
            Problem(rule="commit-missing", where=entry.key, detail=f"{field} {oid} is not a commit in {repo.name}")
            for field, oid in named.items()
            if oid in missing
        ]
    return problems


def _counted(reading: store.SetReading) -> list[Counted]:
    if reading.info is None:
        return []
    rule = reading.info.policy
    return [
        (
            defect,
            policy.bucket(entry.labels, defect, reading.calls, rule),
            (entry.labels.key, defect.id) in reading.calls,
        )
        for entry in reading.entries
        for defect in entry.labels.defects
    ]


def _set_census(reading: store.SetReading, rows: list[Counted]) -> list[str]:
    if reading.info is None:
        return [f"set {reading.id}: {len(reading.keys)} items, not counted: its set.toml is unreadable"]
    lines = _census(f"set {reading.id}", len(reading.keys), rows)
    counted = reading.info.policy.fixer_sources
    excluded = [source for source in COMMIT_SOURCES if source not in counted]
    fixers = f"  fixes counted from {', '.join(counted)}"
    if excluded:
        fixers += f"; excluded-fixer holds those fixed only by {', '.join(excluded)}"
    return [lines[0], f"  content {store.content_hash(reading.path, reading.info.policy)}", fixers, *lines[1:]]


def _census(title: str, items: int, rows: list[Counted]) -> list[str]:
    """The answer key's counts: by bucket, then by each field, all and strict."""
    buckets = Counter(bucket for _, bucket, _ in rows)
    ambiguous = sum(defect.ambiguous for defect, _, _ in rows)
    called = sum(was_called for _, _, was_called in rows)
    strict = sum(buckets[bucket] for bucket in policy.STRICT)
    lenient = sum(buckets[bucket] for bucket in policy.LENIENT)
    lines = [
        f"{title}: {items} items, {len(rows)} defects, {ambiguous} ambiguous, {called} called",
        f"  strict {strict}, lenient {lenient}",
        "  buckets: " + ", ".join(f"{bucket} {buckets[bucket]}" for bucket in policy.BUCKETS),
    ]
    for name, values, value_of in CENSUS_FIELDS:
        every = Counter(value_of(defect) for defect, _, _ in rows)
        scored = Counter(value_of(defect) for defect, bucket, _ in rows if bucket in policy.STRICT)
        listed = [f"{value} {every[value]} ({scored[value]} strict)" for value in values if every[value]]
        lines.append(f"  {name}: {', '.join(listed) or 'none'}")
    return lines
