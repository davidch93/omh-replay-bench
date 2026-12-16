"""`bench sets`: import, list and check the answer keys."""

import argparse
import logging
import tempfile
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import date
from functools import partial
from pathlib import Path

from replay_bench.adapters import corpus, git, proc, store
from replay_bench.cli.common import Commands, Exit, Found, data_root, load_config, problem_lines, refuse
from replay_bench.domain import policy
from replay_bench.domain.checks import Problem, check_item
from replay_bench.domain.model import COMMIT_SOURCES, DEFECT_CLASSES, DETECTABLE_FROM, ORIGINS, SEVERITIES, Defect, Item
from replay_bench.domain.parse import FormatError

log = logging.getLogger(__name__)

type Counted = tuple[Defect, policy.Bucket, bool]
"""One labelled defect, the bucket its set's policy puts it in, and whether the maintainer called it."""

CENSUS_FIELDS: tuple[tuple[str, tuple[str, ...], Callable[[Defect], str]], ...] = (
    ("class", DEFECT_CLASSES, lambda defect: defect.class_),
    ("severity", SEVERITIES, lambda defect: defect.severity),
    ("detectable_from", DETECTABLE_FROM, lambda defect: defect.detectable_from),
    ("origin", ORIGINS, lambda defect: defect.origin),
)


def add(commands: Commands) -> None:
    sets = commands.add_parser("sets", help="the answer keys: import, list and check them")
    sets_commands = sets.add_subparsers(title="commands", metavar="<command>", required=True)

    imports = sets_commands.add_parser(
        "import",
        help="write a set from its hand-written corpus",
        description="Write the corpus at <source> as sets/<set-id>/ under the data root, with a bare clone of each "
        "repo its items name, taken from your own clone under the config's [fields] roots. The corpus is checked as "
        "`bench sets check` checks a set, and nothing is written when anything is wrong (exit 1). Importing an "
        "unchanged corpus again writes nothing; a changed one is refused (exit 3).",
    )
    imports.add_argument("kind", choices=("corpus",), metavar="kind", help="what the source is: corpus")
    imports.add_argument("source", type=Path, help="the corpus's directory, such as corpus/omh-reviews")
    imports.add_argument("set_id", metavar="set-id", help="the new set's name")
    imports.set_defaults(handler=_sets_import)

    listing = sets_commands.add_parser("list", help="list the sets and suites under the data root")
    listing.set_defaults(handler=_sets_list)

    check = sets_commands.add_parser(
        "check",
        help="check sets and print their answer keys' counts",
        description="Parse every file of each set, check that each item's commits are in its bare clone and that "
        "neither its pre_review_head nor its ask gives a labelled fix away, and print the defect counts under each "
        "set's own policy. Exit 1 if anything is wrong.",
    )
    check.add_argument("sets", nargs="*", metavar="set", help="a set to check; several are also checked together")
    check.add_argument("--suite", help="check every set of this suite, and the suite itself")
    check.set_defaults(handler=_sets_check)


def _sets_import(args: argparse.Namespace) -> int:
    if (loaded := load_config()) is None:
        return Exit.USAGE
    source: Path = args.source.absolute()
    if not source.is_dir():
        log.error("sets import: %s is not a directory", source)
        return Exit.USAGE
    try:
        with tempfile.TemporaryDirectory(prefix="bench-import-") as clones:
            read = corpus.read(source, loaded.field_roots, Path(clones))
            problems = [found for entry in read.entries for found in check_item(entry.key, entry.item, entry.labels)]
            problems += _commit_problems(read.entries, lambda item: Path(clones) / f"{store.repo_name(item)}.git")
            if problems:
                return refuse([(args.set_id, problem) for problem in problems], "sets import: nothing is written")
            imported = store.import_set(loaded.data_root, args.set_id, read.plan, date.today())
    except store.StoreError as error:
        log.error("sets import: %s", error)
        return Exit.USAGE
    except store.SetExists as error:
        log.error("sets import: %s", error)
        return Exit.REFUSED
    except (corpus.CorpusError, FormatError, proc.ProcError, OSError) as error:
        log.error("sets import: %s", error)
        return Exit.FOUND
    print(f"{imported.outcome} set {args.set_id}: content {imported.content_hash}")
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
            repo_of = partial(store.repo_path, reading.path)
            found += [(reading.id, problem) for problem in _commit_problems(reading.entries, repo_of)]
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


def _commit_problems(entries: Iterable[store.Entry], repo_of: Callable[[Item], Path]) -> list[Problem]:
    """Each item whose repo has no bare clone where `repo_of` places it, whose commits the clone lacks, or whose
    `pre_review_head` holds a labelled fix already, so a role would be scored on a defect that is not there.

    Raises:
        proc.ProcError: git cannot be started, or a lookup ran past its bound.
    """
    problems: list[Problem] = []
    for entry in entries:
        head = entry.item.pre_review_head
        fixes = [commit.oid for commit in entry.labels.commits]
        named = [("pre_review_head", head), ("fetch.base", entry.item.fetch_base), *(("the fix", oid) for oid in fixes)]
        repo = repo_of(entry.item)
        try:
            missing = git.missing_commits(repo, [oid for _, oid in named])
        except git.NotARepository:
            problems.append(Problem(rule="repo-missing", where=entry.key, detail=f"no bare clone at {repo}"))
            continue
        problems += [
            Problem(rule="commit-missing", where=entry.key, detail=f"{field} {oid} is not a commit in {repo.name}")
            for field, oid in named
            if oid in missing
        ]
        problems += [
            Problem(rule="fix-in-head", where=entry.key, detail=f"pre_review_head {head} already holds the fix {oid}")
            for oid in fixes
            if not {head, oid} & set(missing) and git.contains(repo, head, oid)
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
    seen = reading.info.policy.detectable_from
    view = f"  defects counted when found from {', '.join(seen)}"
    if beyond := [source for source in DETECTABLE_FROM if source not in seen]:
        view += f"; out-of-view holds those that take {', '.join(beyond)}"
    content = f"  content {store.content_hash(reading.path, reading.info.policy)}"
    return [lines[0], content, fixers, view, *lines[1:]]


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
