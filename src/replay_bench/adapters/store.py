"""Sets, suites, runs and rounds on disk, under the data root: the one module that reads or writes them.

A set is a directory, `sets/<set>/`, whose name is the set's id:

- `set.toml`: its description, provenance and `[policy]`;
- `calls.toml`: the maintainer's calls on ambiguous defects, one table per item key. Without the file no call is made;
- `items/<key>/`: `item.json` and `labels.json`;
- `repos/<name>.git`: a bare clone of each repo its items name, by the repo's last path segment.

A suite is a file, `suites/<suite>.toml`, whose `sets` lists set ids in order.

A run is a directory, `runs/<run>/`: its `manifest.json`, and each item's `<key>.findings.json`, with its
`<key>.events.jsonl` and `<key>.prompt.md` where the run kept them, and its `run.log`. A run is written item by item:
its manifest before the first item, then each item's prompt and events as they come and its findings last, so an item
with no findings file never ended, and running the run again runs it. Running an item again first sets its earlier
attempt aside, where its role ran, as `attempts/<key>/<n>.*`, numbered from 1: what that attempt streamed and spent
stays, and the run's budget counts it. Nothing reads `attempts/` but `bench run`, which also holds `runs/.<run>.lock`
while it runs the run, so only one process runs it at a time.

A round is a directory, `rounds/<round>/`, and `matches/<run>/` in it holds one run's grades: `grades.json`, how
they were applied, and each graded item's `<key>.match.json`. A run's grades live in their round, so grading a run
again in a new round leaves the run as it was. Grades name the replies they grade only by item key, so a run's
findings never change under them: a run is written only under an id no round grades or blinds.

A round `bench match prep` made also holds its `manifest.json`, each item's blinded `bundles/<key>.bundle.json`, and
under `verdicts/<matcher>/` each matcher's `<key>.verdict.json`, with the record `matcher.json` and the sessions
`<key>.attempts.jsonl` of a matcher `bench match grade` ran; a matcher `bench match import` made holds only verdicts,
written whole. Its `adjudication.json` holds the settled disputes, and its `matches/` what `bench match apply` writes
there. Which run each side is lives apart, under the keys root, as `<round>.json`: no matcher is pointed there.
`bench match grade` holds `rounds/<round>/.grade.lock` while it grades.

A round's `calibrations/<calibration>/` holds what `bench match draw` drew from its verdicts for a person to call:
`calibration.json`, the grades drawn; `sheet.md`, what the person reads to call them, which nothing reads back; and
`calls.toml`, the person's calls, which `bench match draw` writes with no grade called and nothing overwrites. No
other command reads `calibrations/`.

A set and a run's grades in a round are each written whole or not at all: each is built in a staging directory
beside its place, named with a leading dot, and renamed in. A name with a leading dot is never an id. A file
`bench run` writes is written whole the same way, beside its place.
"""

import fcntl
import hashlib
import json
import re
import shutil
import tempfile
import tomllib
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import BinaryIO, Literal

from replay_bench.domain import host as host_rules
from replay_bench.domain.checks import Problem, check_calls, check_item, check_unique_keys
from replay_bench.domain.model import (
    Applied,
    Assignment,
    Attempt,
    Bundle,
    Calibration,
    Calls,
    Event,
    Finding,
    Findings,
    Item,
    JsonValue,
    LabelSet,
    Match,
    MatcherRecord,
    Policy,
    Provenance,
    RoundManifest,
    RunFacts,
    RunManifest,
    SetInfo,
    Settlement,
    Spot,
    SpotCall,
    Suite,
    Verdict,
)
from replay_bench.domain.parse import (
    NAME,
    NAME_SHAPE,
    SCHEMA_VERSION,
    FormatError,
    parse_adjudication,
    parse_assignment,
    parse_attempt,
    parse_bundle,
    parse_calibration,
    parse_calls,
    parse_event,
    parse_findings,
    parse_grades_info,
    parse_item,
    parse_labels,
    parse_match,
    parse_matcher_record,
    parse_round_manifest,
    parse_run_manifest,
    parse_set_info,
    parse_spot_calls,
    parse_suite,
    parse_verdict,
)

SETS = "sets"
SUITES = "suites"
SET_FILE = "set.toml"
CALLS_FILE = "calls.toml"
ITEMS = "items"
REPOS = "repos"
ITEM_FILE = "item.json"
LABELS_FILE = "labels.json"
RUNS = "runs"
ROUNDS = "rounds"
MATCHES = "matches"
MANIFEST_FILE = "manifest.json"
GRADES_FILE = "grades.json"
FINDINGS_SUFFIX = ".findings.json"
EVENTS_SUFFIX = ".events.jsonl"
PROMPT_SUFFIX = ".prompt.md"
MATCH_SUFFIX = ".match.json"
RUN_LOG = "run.log"
ATTEMPTS = "attempts"
BUNDLES = "bundles"
VERDICTS = "verdicts"
BUNDLE_SUFFIX = ".bundle.json"
VERDICT_SUFFIX = ".verdict.json"
ATTEMPTS_SUFFIX = ".attempts.jsonl"
MATCHER_FILE = "matcher.json"
ADJUDICATION_FILE = "adjudication.json"
GRADE_LOCK = ".grade.lock"
CALIBRATIONS = "calibrations"
CALIBRATION_FILE = "calibration.json"
SHEET_FILE = "sheet.md"

SET_HEADER = "# Written by the set's import. [policy] is the maintainer's to edit; the rest records the import."
CALLS_HEADER = """\
# The maintainer's calls on ambiguous defects: one table per item key, setting each called defect's id to "keep" (a
# real defect a reviewer should have caught), "drop" (not a defect) or "out" (real, but outside what a PR reviewer
# could be asked to find). Edit it here; nothing overwrites it.
"""


SPOT_CALLS_HEADER = """\
# {by}'s calls on the grades calibration {calibration} drew from round {round}: one table per grade, by item key, side
# and defect id, as sheet.md beside this file sets each one out. Set each grade to "hit", "partial" or "miss", as you
# judge it, and give the reason that decided it in why. Edit it here; nothing overwrites it. bench match agree {round}
# {calibration} compares the calls with every matcher of the round once each grade is called, and shows no matcher's
# grade before. Nothing else is blind: until then, run no other command on round {round}, and read none of its files
# but this one and sheet.md.
"""


class StoreError(Exception):
    """A set, suite, run or round that is not there, a name that cannot be one, sets named in a way no selection can
    read, or a place that holds something else."""


class SetExists(Exception):
    """An import onto a set that holds other content than its source would give. The set is left as it is."""


class RunBusy(Exception):
    """A run that another process holds while it runs."""


class RoundExists(Exception):
    """A prep onto a round id, or a blinding assignment, that is there already. Both are left as they are."""


class RoundBusy(Exception):
    """A round that another process holds while it grades."""


class CalibrationExists(Exception):
    """A round holds a calibration of that id already: `bench match draw` never writes over a person's calls."""


class MatcherExists(Exception):
    """An import onto a matcher id a round holds files of already. They are left as they are."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Entry:
    """One item of a set whose `item.json` and `labels.json` both parsed."""

    key: str
    """Its directory's name, which both files must give as their `key`."""
    item: Item
    labels: LabelSet


@dataclass(frozen=True, slots=True, kw_only=True)
class SetReading:
    """A set as read: every file that parsed, and an `unreadable` problem for each one that did not."""

    id: str
    path: Path
    info: SetInfo | None
    """None when `set.toml` itself is unreadable."""
    calls: Calls
    keys: tuple[str, ...]
    """Every item directory, in order, whether its files parsed or not."""
    entries: tuple[Entry, ...]
    problems: tuple[Problem, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Selection:
    """Sets read together, as a command names them, with every problem in their answer keys that a parse or a check
    finds without git: unreadable files, files that disagree, calls on no defect, and a key two sets hold."""

    name: str
    """The suite's name, or `together` for sets named one by one."""
    readings: tuple[SetReading, ...]
    problems: tuple[tuple[str, Problem], ...]
    """Each problem beside the set it is in, or beside `name` for a key that two sets hold."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RunReading:
    """A run as read: its manifest, every findings file that parsed, and an `unreadable` problem for each one that did
    not."""

    id: str
    manifest: RunManifest
    findings: Mapping[str, Findings]
    problems: tuple[Problem, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class GradesReading:
    """One run's grades in one round as read: how they were applied, every match file that parsed, and an
    `unreadable` problem for each one that did not."""

    round: str
    applied: Applied
    matches: Mapping[str, Match]
    problems: tuple[Problem, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class MatcherReading:
    """One matcher's files in a round, as read: its record where `bench match grade` ran it, every verdict that
    parsed and every session it ran, by item key."""

    id: str
    record: MatcherRecord | None
    verdicts: Mapping[str, Verdict]
    attempts: Mapping[str, tuple[Attempt, ...]]


@dataclass(frozen=True, slots=True, kw_only=True)
class RoundReading:
    """A round `bench match prep` made, as read: every file that parsed, and an `unreadable` problem beside the place
    of each one that did not, `bundles`, `matcher <id>` or `adjudication`."""

    id: str
    path: Path
    manifest: RoundManifest
    bundles: Mapping[str, Bundle]
    matchers: Mapping[str, MatcherReading]
    settlements: tuple[Settlement, ...]
    problems: tuple[tuple[str, Problem], ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class CalibrationReading:
    """A calibration `bench match draw` made, as read: the grades it drew and the person's calls on them so far."""

    id: str
    path: Path
    calibration: Calibration
    calls: Mapping[Spot, SpotCall]


@dataclass(frozen=True, slots=True)
class VerdictFiles:
    """Where a round keeps one matcher's verdict on one item, and its sessions on it."""

    verdict: Path
    attempts: Path


@dataclass(frozen=True, slots=True)
class Copy:
    """One path an import copies from its source into the set: a file, or a directory copied whole."""

    to: PurePosixPath
    """Relative to the set's directory."""
    source: Path


@dataclass(frozen=True, slots=True, kw_only=True)
class SetPlan:
    """What an importer read from its source, for `import_set` to write. `import_set` writes `set.toml` and
    `calls.toml` itself, so neither a copy nor a document names either."""

    kind: str
    source: Path
    description: str
    policy: Policy
    calls: Calls
    copies: tuple[Copy, ...] = ()
    documents: Mapping[str, Mapping[str, object]] = MappingProxyType({})
    """The JSON files the importer made rather than copied, each by its path in the set."""


@dataclass(frozen=True, slots=True)
class Imported:
    outcome: Literal["created", "unchanged"]
    content_hash: str


def set_path(data_root: Path, set_id: str) -> Path:
    """Where set `set_id` lives. Raises `StoreError` for an id that is not a name."""
    return data_root / SETS / _name(set_id, "set")


def set_ids(data_root: Path) -> list[str]:
    """The ids of the sets under `data_root`, sorted: every directory with a set's name that holds a `set.toml`. An
    interrupted import's staging directory starts with a dot, so it is never one."""
    directory = data_root / SETS
    if not directory.is_dir():
        return []
    return sorted(
        path.name for path in directory.iterdir() if NAME.fullmatch(path.name) and (path / SET_FILE).is_file()
    )


def suite_names(data_root: Path) -> list[str]:
    directory = data_root / SUITES
    if not directory.is_dir():
        return []
    return sorted(path.stem for path in directory.glob("*.toml") if NAME.fullmatch(path.stem))


def read_suite(data_root: Path, name: str) -> Suite:
    """Suite `name`. Raises `StoreError` when there is no such suite, and `FormatError` when its file is unreadable."""
    path = data_root / SUITES / f"{_name(name, 'suite')}.toml"
    if not path.is_file():
        raise StoreError(f"no suite {name!r}: {path} is not a file")
    return parse_suite(load_toml(path), path)


def read_set(data_root: Path, set_id: str) -> SetReading:
    """Read every file of set `set_id` that the domain parses, going on past each one that does not parse.

    Raises:
        StoreError: there is no such set.
    """
    path = set_path(data_root, set_id)
    if not (path / SET_FILE).is_file():
        raise StoreError(f"no set {set_id!r}: {path} holds no {SET_FILE}")
    problems: list[Problem] = []

    def attempt[T](relative: str, parse: Callable[[object, Path], T], load: Callable[[Path], object]) -> T | None:
        try:
            return parse(load(path / relative), path / relative)
        except FormatError as error:
            problems.append(_unreadable(relative, error))
            return None

    info = attempt(SET_FILE, parse_set_info, load_toml)
    calls = attempt(CALLS_FILE, parse_calls, load_toml) if (path / CALLS_FILE).exists() else None
    items = path / ITEMS
    keys = tuple(sorted(entry.name for entry in items.iterdir() if entry.is_dir())) if items.is_dir() else ()
    entries: list[Entry] = []
    for key in keys:
        item = attempt(f"{ITEMS}/{key}/{ITEM_FILE}", parse_item, load_json)
        labels = attempt(f"{ITEMS}/{key}/{LABELS_FILE}", parse_labels, load_json)
        if item is not None and labels is not None:
            entries.append(Entry(key=key, item=item, labels=labels))
    return SetReading(
        id=set_id,
        path=path,
        info=info,
        calls=calls if calls is not None else MappingProxyType({}),
        keys=keys,
        entries=tuple(entries),
        problems=tuple(problems),
    )


def select(data_root: Path, *, sets: Sequence[str] = (), suite: str | None = None) -> Selection:
    """Read sets `sets`, or every set of `suite`, together: exactly one of the two.

    Raises:
        StoreError: both or neither are given; a set or the suite is not there, or a name cannot be one; or a set is
            named twice, which would count its defects twice.
        FormatError: the suite's file is unreadable.
    """
    if bool(sets) == (suite is not None):
        raise StoreError("name the sets, or a suite: one of the two")
    ids = read_suite(data_root, suite).sets if suite is not None else tuple(sets)
    if twice := [set_id for set_id, times in Counter(ids).items() if times > 1]:
        raise StoreError(f"{', '.join(twice)} named more than once")
    readings = [read_set(data_root, set_id) for set_id in ids]
    name = suite if suite is not None else "together"
    problems: list[tuple[str, Problem]] = []
    for reading in readings:
        found = list(reading.problems)
        for entry in reading.entries:
            found += check_item(entry.key, entry.item, entry.labels)
        found += check_calls(reading.calls, (entry.labels for entry in reading.entries))
        problems += [(reading.id, problem) for problem in found]
    if len(readings) > 1:
        problems += [(name, problem) for problem in check_unique_keys({r.id: r.keys for r in readings})]
    return Selection(name=name, readings=tuple(readings), problems=tuple(problems))


def repo_name(item: Item) -> str:
    """The bare clone's name for `item`'s repo: the repo's last path segment, as `repos/<name>.git` holds it."""
    return PurePosixPath(item.repo).name


def repo_path(set_dir: Path, item: Item) -> Path:
    return set_dir / REPOS / f"{repo_name(item)}.git"


def content_hash(directory: Path, policy: Policy) -> str:
    """The sha256, in hex, of the answer key in set directory `directory`, whose `set.toml` gives `policy`: of the
    sorted list of each file's path and sha256, with `set.toml` counted by its `[policy]` alone, and `repos/` left
    out. A run manifest records it, so a run names the exact answer key it was scored on. The description and
    provenance record where the key came from, not what it is, so one source imported on two days or from two paths
    gives one hash. The items name each commit of a clone they rest on by its id, and two clones of one history
    differ in their packs."""
    files = [
        (relative, _file_hash(file))
        for relative, file in _files(directory, PurePosixPath())
        if relative != SET_FILE and not _in_repos(relative)
    ]
    policy_digest = hashlib.sha256(_render_policy(policy).encode()).hexdigest()
    return _tree_hash([*files, (f"{SET_FILE} [policy]", policy_digest)])


def import_set(data_root: Path, set_id: str, plan: SetPlan, today: date) -> Imported:
    """Write `plan` as set `set_id`; or write nothing when the set exists and its import took the same content.

    Raises:
        SetExists: the set exists and its import took other content.
        StoreError: the set's place holds something that is not a set, or `set_id` is not a name.
        FormatError: the existing set's `set.toml` is unreadable.
        OSError: a source cannot be read or the set cannot be written. Nothing is left in the set's place.
    """
    target = set_path(data_root, set_id)
    calls = _render_calls(plan.calls).encode()
    source_hash = _tree_hash([*_planned_files(plan), (CALLS_FILE, hashlib.sha256(calls).hexdigest())])
    if target.exists():
        if not (target / SET_FILE).is_file():
            raise StoreError(f"{target} exists and holds no {SET_FILE}")
        existing = parse_set_info(load_toml(target / SET_FILE), target / SET_FILE)
        recorded = existing.provenance
        if recorded.source_hash != source_hash:
            raise SetExists(
                f"set {set_id!r} was imported from other content ({recorded.kind} at {recorded.source}, on "
                f"{recorded.imported}): import the changed source under a new set id, and copy over any call made in "
                f"{target / CALLS_FILE}. This set is left as it is."
            )
        return Imported("unchanged", content_hash(target, existing.policy))

    info = SetInfo(
        description=plan.description,
        provenance=Provenance(kind=plan.kind, source=str(plan.source), imported=today, source_hash=source_hash),
        policy=plan.policy,
    )
    written = {name: _render_json(value) for name, value in plan.documents.items()}
    _write_whole(target, plan.copies, {**written, CALLS_FILE: calls, SET_FILE: _render_set_info(info).encode()})
    return Imported("created", content_hash(target, info.policy))


def run_path(data_root: Path, run_id: str) -> Path:
    """Where run `run_id` lives. Raises `StoreError` for an id that is not a name."""
    return data_root / RUNS / _name(run_id, "run")


def grades_path(data_root: Path, round_id: str, run_id: str) -> Path:
    """Where run `run_id`'s grades in round `round_id` live. Raises `StoreError` for an id that is not a name."""
    return data_root / ROUNDS / _name(round_id, "round") / MATCHES / _name(run_id, "run")


def read_run(data_root: Path, run_id: str) -> RunReading:
    """Read run `run_id`'s manifest and every findings file, going on past each findings file that does not parse.

    Raises:
        StoreError: there is no such run.
        FormatError: its manifest is unreadable.
    """
    path = run_path(data_root, run_id)
    manifest = path / MANIFEST_FILE
    if not manifest.is_file():
        raise StoreError(f"no run {run_id!r}: {path} holds no {MANIFEST_FILE}")
    findings, problems = _read_each(path, FINDINGS_SUFFIX, parse_findings)
    return RunReading(
        id=run_id,
        manifest=parse_run_manifest(load_json(manifest), manifest),
        findings=MappingProxyType(findings),
        problems=tuple(problems),
    )


def run_rounds(data_root: Path, run_id: str) -> list[str]:
    """The rounds that hold grades of run `run_id`, sorted by name with numbers by value, so round 2 comes before
    round 10."""
    rounds = data_root / ROUNDS
    if not rounds.is_dir():
        return []
    graded = [
        path.name
        for path in rounds.iterdir()
        if NAME.fullmatch(path.name) and (path / MATCHES / _name(run_id, "run") / GRADES_FILE).is_file()
    ]
    return sorted(graded, key=_natural)


def rounds_naming(data_root: Path, run_id: str) -> list[str]:
    """The rounds that grade run `run_id`, and those `bench match prep` made over it that have not graded it yet: a
    round's bundles hold the run's findings as they were, so the run's are never written again either way.

    Raises:
        FormatError: a round's manifest is unreadable.
    """
    rounds = data_root / ROUNDS
    prepped = (
        [
            path.name
            for path in rounds.iterdir()
            if NAME.fullmatch(path.name)
            and (manifest := path / MANIFEST_FILE).is_file()
            and run_id in parse_round_manifest(load_json(manifest), manifest).runs
        ]
        if rounds.is_dir()
        else []
    )
    return sorted({*run_rounds(data_root, run_id), *prepped}, key=_natural)


def read_grades(data_root: Path, round_id: str, run_id: str) -> GradesReading:
    """Read run `run_id`'s grades in round `round_id`, going on past each match file that does not parse.

    Raises:
        StoreError: the round holds no grades of the run.
        FormatError: their `grades.json` is unreadable.
    """
    path = grades_path(data_root, round_id, run_id)
    info = path / GRADES_FILE
    if not info.is_file():
        raise StoreError(f"round {round_id!r} holds no grades of run {run_id!r}: {path} holds no {GRADES_FILE}")
    matches, problems = _read_each(path, MATCH_SUFFIX, parse_match)
    return GradesReading(
        round=round_id,
        applied=parse_grades_info(load_json(info), info),
        matches=MappingProxyType(matches),
        problems=tuple(problems),
    )


@dataclass(frozen=True, slots=True)
class ItemFiles:
    """Where a run keeps one item's files."""

    findings: Path
    events: Path
    prompt: Path
    attempts: Path
    """The directory its earlier attempts are set aside in."""


def item_files(data_root: Path, run_id: str, key: str) -> ItemFiles:
    run = run_path(data_root, run_id)
    return ItemFiles(
        run / f"{key}{FINDINGS_SUFFIX}",
        run / f"{key}{EVENTS_SUFFIX}",
        run / f"{key}{PROMPT_SUFFIX}",
        run / ATTEMPTS / key,
    )


def set_aside(files: ItemFiles) -> int | None:
    """Move the files of an item's earlier attempt into `files.attempts` as `<n>.findings.json`, `<n>.events.jsonl` and
    `<n>.prompt.md`, under the next free number, and return it. An attempt is set aside only where its role ran, which
    its events file shows; a record of an item that never started spent nothing, and is replaced (None).

    Raises:
        OSError: a file cannot be moved.
    """
    if not files.events.is_file():
        return None
    files.attempts.mkdir(parents=True, exist_ok=True)
    taken = [int(name) for path in files.attempts.iterdir() if (name := path.name.split(".", 1)[0]).isdigit()]
    number = max(taken, default=0) + 1
    for held, suffix in (
        (files.findings, FINDINGS_SUFFIX),
        (files.events, EVENTS_SUFFIX),
        (files.prompt, PROMPT_SUFFIX),
    ):
        if held.is_file():
            held.replace(files.attempts / f"{number}{suffix}")
    return number


def read_events(path: Path) -> list[Event]:
    """The events an item's events file keeps, read as its run read them while they streamed: each line that opens an
    object, with the CLI's own notices skipped. Lines end at line feeds alone, as the stream's did: an event may hold a
    raw U+2028, which `str.splitlines` would split it at.

    Raises:
        FormatError: the file is missing or unreadable, or a line that opens an object is not an event.
    """
    lines = _text(path, newline="").split("\n")
    return [parse_event(_json_line(line, path), path) for line in lines if line.lstrip().startswith("{")]


def attempts_of(data_root: Path, run_id: str) -> list[Findings]:
    """The findings of every attempt run `run_id` has set aside: what they spent is the run's too.

    Raises:
        FormatError: one does not parse.
    """
    directory = run_path(data_root, run_id) / ATTEMPTS
    return [parse_findings(load_json(path), path) for path in sorted(directory.glob(f"*/*{FINDINGS_SUFFIX}"))]


def hold_run(data_root: Path, run_id: str) -> BinaryIO:
    """Hold run `run_id` for this process until the returned file is closed. Two `bench run`s of one run would each
    remake the checkouts the other's roles are reading and write the other's findings files, so the second is refused.
    The hold is a lock on `runs/.<run>.lock`, which the system lets go however the process ends.

    Raises:
        RunBusy: another process holds the run.
        StoreError: `run_id` is not a name.
        OSError: the lock file cannot be opened.
    """
    runs = data_root / RUNS
    runs.mkdir(parents=True, exist_ok=True)
    held = (runs / f".{_name(run_id, 'run')}.lock").open("ab")
    try:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        held.close()
        raise RunBusy(f"run {run_id!r} is running in another process: let it end, or stop it") from None
    return held


def begin_run(data_root: Path, run_id: str, manifest: RunManifest) -> Path:
    """Write the manifest of run `run_id`, which `bench run` is about to run, and return the run's directory.

    Raises:
        StoreError: `run_id` is not a name, or the run has a manifest already.
        OSError: the manifest cannot be written.
    """
    directory = run_path(data_root, run_id)
    if (directory / MANIFEST_FILE).exists():
        raise StoreError(f"run {run_id!r} has a manifest already, at {directory / MANIFEST_FILE}")
    directory.mkdir(parents=True, exist_ok=True)
    _write_file(directory / MANIFEST_FILE, _render_json(_manifest_json(manifest)))
    return directory


def write_findings(path: Path, findings: Findings, diagnostics: Mapping[str, JsonValue]) -> None:
    """Write one item's `findings`, with `diagnostics` beside them: what the runner saw, which no reader parses.
    Raises `OSError`."""
    _write_file(path, _render_json(_findings_json(findings, diagnostics)))


def round_path(data_root: Path, round_id: str) -> Path:
    """Where round `round_id` lives. Raises `StoreError` for an id that is not a name."""
    return data_root / ROUNDS / _name(round_id, "round")


def assignment_path(keys_root: Path, round_id: str) -> Path:
    """Where round `round_id`'s blinding assignment lives. Raises `StoreError` for an id that is not a name."""
    return keys_root / f"{_name(round_id, 'round')}.json"


def prep_round(
    data_root: Path,
    keys_root: Path,
    round_id: str,
    manifest: RoundManifest,
    bundles: Sequence[Bundle],
    assignment: Assignment,
) -> Path:
    """Write round `round_id` whole, from its `manifest` and `bundles`, and its `assignment` under `keys_root`, and
    return the round's directory. The assignment is written first and removed again if the round cannot be, so a
    round never stands without its key.

    Raises:
        RoundExists: the round, or an assignment of its id, is there already. Nothing is written.
        StoreError: `round_id` is not a name.
        OSError: a file cannot be written. Nothing is left half written.
    """
    target, key_file = round_path(data_root, round_id), assignment_path(keys_root, round_id)
    if target.exists():
        raise RoundExists(f"round {round_id!r} is there already, at {target}: prep a new round id")
    if key_file.exists():
        raise RoundExists(
            f"an assignment of round {round_id!r} is there already, at {key_file}, with no round beside it: remove it, "
            "or prep a new round id"
        )
    keys_root.mkdir(parents=True, exist_ok=True)
    _write_file(key_file, _render_json(_assignment_json(assignment)))
    written = {MANIFEST_FILE: _render_json(_round_manifest_json(manifest))}
    written |= {f"{BUNDLES}/{entry.key}{BUNDLE_SUFFIX}": _render_json(_bundle_json(entry)) for entry in bundles}
    try:
        _write_whole(target, (), written)
    except BaseException:
        key_file.unlink(missing_ok=True)
        raise
    return target


def read_round(data_root: Path, round_id: str) -> RoundReading:
    """Read round `round_id`, going on past each bundle, verdict, record, session line or adjudication that does not
    parse.

    Raises:
        StoreError: there is no such round: no `bench match prep` made it.
        FormatError: its manifest is unreadable.
    """
    path = round_path(data_root, round_id)
    manifest = path / MANIFEST_FILE
    if not manifest.is_file():
        raise StoreError(f"round {round_id!r} is not there: bench match reads a round bench match prep made")
    bundles, unbundled = _read_each(path / BUNDLES, BUNDLE_SUFFIX, parse_bundle)
    problems = [("bundles", problem) for problem in unbundled]
    matchers: dict[str, MatcherReading] = {}
    verdicts_dir = path / VERDICTS
    for directory in sorted(verdicts_dir.iterdir()) if verdicts_dir.is_dir() else []:
        if directory.is_dir() and NAME.fullmatch(directory.name):
            matchers[directory.name], found = _read_matcher(directory)
            problems += [(f"matcher {directory.name}", problem) for problem in found]
    settlements: tuple[Settlement, ...] = ()
    if (adjudication := path / ADJUDICATION_FILE).is_file():
        try:
            settlements = parse_adjudication(load_json(adjudication), adjudication)
        except FormatError as error:
            problems.append(("adjudication", _unreadable(ADJUDICATION_FILE, error)))
    return RoundReading(
        id=round_id,
        path=path,
        manifest=parse_round_manifest(load_json(manifest), manifest),
        bundles=MappingProxyType(bundles),
        matchers=MappingProxyType(matchers),
        settlements=settlements,
        problems=tuple(problems),
    )


def read_assignment(keys_root: Path, round_id: str) -> Assignment:
    """Read round `round_id`'s blinding assignment.

    Raises:
        StoreError: the keys root holds none for the round.
        FormatError: it is unreadable.
    """
    path = assignment_path(keys_root, round_id)
    if not path.is_file():
        raise StoreError(f"the keys root holds no assignment of round {round_id!r}: {path} is not there")
    return parse_assignment(load_json(path), path)


def verdict_files(data_root: Path, round_id: str, matcher: str, key: str) -> VerdictFiles:
    """Where matcher `matcher`'s verdict on item `key` and its sessions on it live. Raises `StoreError` for a matcher
    id that is not a name."""
    directory = round_path(data_root, round_id) / VERDICTS / _name(matcher, "matcher")
    return VerdictFiles(directory / f"{key}{VERDICT_SUFFIX}", directory / f"{key}{ATTEMPTS_SUFFIX}")


def write_matcher_record(data_root: Path, round_id: str, matcher: str, record: MatcherRecord) -> None:
    """Write matcher `matcher`'s record, making its directory. Raises `StoreError` for an id that is not a name,
    `OSError`."""
    directory = round_path(data_root, round_id) / VERDICTS / _name(matcher, "matcher")
    directory.mkdir(parents=True, exist_ok=True)
    _write_file(directory / MATCHER_FILE, _render_json(_matcher_json(record)))


def write_matcher(data_root: Path, round_id: str, matcher: str, verdicts: Mapping[str, Verdict]) -> Path:
    """Write a new matcher `matcher` of round `round_id` whole, holding only `verdicts` by item key and no record, as a
    manual matcher's: `bench match import`'s. Return its directory.

    Raises:
        MatcherExists: the round holds a matcher of that id. Nothing is written.
        StoreError: an id is not a name.
        OSError: a verdict cannot be written. Nothing is left half written.
    """
    target = round_path(data_root, round_id) / VERDICTS / _name(matcher, "matcher")
    if target.exists():
        raise MatcherExists(
            f"round {round_id!r} holds a matcher {matcher!r} already, at {target}: import as another id"
        )
    _write_whole(target, (), {f"{key}{VERDICT_SUFFIX}": _render_json(_verdict_json(v)) for key, v in verdicts.items()})
    return target


def write_verdict(path: Path, verdict: Verdict) -> None:
    """Write one verdict whole. Raises `OSError`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_file(path, _render_json(_verdict_json(verdict)))


def append_attempt(path: Path, attempt: Attempt) -> None:
    """Add one session's line to a matcher's attempts on an item: a session is never forgotten, since it spent. Raises
    `OSError`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"schema_version": SCHEMA_VERSION, **_attempt_json(attempt)}, ensure_ascii=False)
    with path.open("a", encoding="utf-8") as attempts:
        attempts.write(line + "\n")


def write_adjudication(data_root: Path, round_id: str, settlements: Sequence[Settlement]) -> None:
    """Write round `round_id`'s settlements whole, in place of any it held. Raises `StoreError`, `OSError`."""
    value = {"settlements": [_settlement_json(entry) for entry in settlements]}
    _write_file(round_path(data_root, round_id) / ADJUDICATION_FILE, _render_json(value))


def apply_round(data_root: Path, round_id: str, grades: Mapping[str, Mapping[str, Match]], applied: Applied) -> None:
    """Write each run's `grades` in round `round_id`, by item key, as `bench match apply` made them, in place of any
    grades the round held of the run. Each run's grades are replaced whole.

    Raises:
        StoreError: an id is not a name.
        OSError: a run's grades cannot be written; that run's grades are left as they were.
    """
    info = _render_json({"applied": _applied_json(applied)})
    for run_id, matches in grades.items():
        target = grades_path(data_root, round_id, run_id)
        written = {GRADES_FILE: info} | {
            f"{key}{MATCH_SUFFIX}": _render_json(_match_json(match)) for key, match in matches.items()
        }
        if not target.exists():
            _write_whole(target, (), written)
            continue
        old = target.with_name(f".{target.name}.replaced")
        shutil.rmtree(old, ignore_errors=True)
        staging = target.with_name(f".{target.name}.applying")
        shutil.rmtree(staging, ignore_errors=True)
        _write_whole(staging, (), written)
        target.rename(old)
        staging.rename(target)
        shutil.rmtree(old, ignore_errors=True)


def hold_round(data_root: Path, round_id: str) -> BinaryIO:
    """Hold round `round_id` for this process's grading until the returned file is closed: two `bench match grade`s of
    one round would each run a session for the same verdict, so the second is refused.

    Raises:
        RoundBusy: another process holds the round.
        StoreError: `round_id` is not a name.
        OSError: the lock file cannot be opened.
    """
    held = (round_path(data_root, round_id) / GRADE_LOCK).open("ab")
    try:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        held.close()
        raise RoundBusy(f"round {round_id!r} is being graded in another process: let it end, or stop it") from None
    return held


def calibration_path(data_root: Path, round_id: str, calibration_id: str) -> Path:
    """Where round `round_id`'s calibration `calibration_id` lives. Raises `StoreError` for an id that is not a
    name."""
    return round_path(data_root, round_id) / CALIBRATIONS / _name(calibration_id, "calibration")


def draw_calibration(data_root: Path, round_id: str, calibration_id: str, calibration: Calibration, sheet: str) -> Path:
    """Write round `round_id`'s calibration `calibration_id` whole: the grades `calibration` drew, the `sheet` a person
    reads to call them, and the calls file with no grade called. Return its directory.

    Raises:
        CalibrationExists: the round holds one of that id. Nothing is written.
        StoreError: an id is not a name.
        OSError: a file cannot be written. Nothing is left half written.
    """
    target = calibration_path(data_root, round_id, calibration_id)
    if target.exists():
        raise CalibrationExists(
            f"round {round_id!r} holds a calibration {calibration_id!r} already, at {target}: draw under a new id"
        )
    written = {
        CALIBRATION_FILE: _render_json(_calibration_json(calibration)),
        SHEET_FILE: sheet.encode(),
        CALLS_FILE: _render_spot_calls(round_id, calibration_id, calibration).encode(),
    }
    _write_whole(target, (), written)
    return target


def read_calibration(data_root: Path, round_id: str, calibration_id: str) -> CalibrationReading:
    """Read round `round_id`'s calibration `calibration_id`.

    Raises:
        StoreError: the round holds no such calibration, or an id is not a name.
        FormatError: its `calibration.json` or its `calls.toml` is unreadable.
    """
    path = calibration_path(data_root, round_id, calibration_id)
    drawn = path / CALIBRATION_FILE
    if not drawn.is_file():
        raise StoreError(
            f"round {round_id!r} holds no calibration {calibration_id!r}: bench match draw {round_id} makes one"
        )
    calls = path / CALLS_FILE
    return CalibrationReading(
        id=calibration_id,
        path=path,
        calibration=parse_calibration(load_json(drawn), drawn),
        calls=parse_spot_calls(load_toml(calls), calls),
    )


def _read_matcher(directory: Path) -> tuple[MatcherReading, list[Problem]]:
    record: MatcherRecord | None = None
    problems: list[Problem] = []
    if (record_file := directory / MATCHER_FILE).is_file():
        try:
            record = parse_matcher_record(load_json(record_file), record_file)
        except FormatError as error:
            problems.append(_unreadable(MATCHER_FILE, error))
    verdicts, unreadable = _read_each(directory, VERDICT_SUFFIX, parse_verdict)
    attempts: dict[str, tuple[Attempt, ...]] = {}
    for file in sorted(directory.glob(f"*{ATTEMPTS_SUFFIX}")):
        try:
            attempts[file.name.removesuffix(ATTEMPTS_SUFFIX)] = tuple(
                parse_attempt(_json_line(line, file), file) for line in _text(file).splitlines() if line.strip()
            )
        except FormatError as error:
            problems.append(_unreadable(file.name, error))
    reading = MatcherReading(
        id=directory.name, record=record, verdicts=MappingProxyType(verdicts), attempts=MappingProxyType(attempts)
    )
    return reading, [*problems, *unreadable]


def _json_line(line: str, path: Path) -> object:
    try:
        return json.loads(line)
    except json.JSONDecodeError as error:
        raise FormatError(path, "", f"a line that is not JSON: {error}") from error


def load_json(path: Path) -> object:
    """`path`'s decoded JSON. Raises `FormatError`: the file is missing, unreadable, not UTF-8 or not JSON."""
    text = _text(path)
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise FormatError(path, "", f"not valid JSON: {error}") from error


def load_toml(path: Path) -> dict[str, object]:
    """`path`'s decoded TOML. Raises `FormatError`: the file is missing, unreadable, not UTF-8 or not TOML."""
    text = _text(path)
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise FormatError(path, "", f"not valid TOML: {error}") from error


def _text(path: Path, *, newline: str | None = None) -> str:
    try:
        return path.read_text(encoding="utf-8", newline=newline)
    except FileNotFoundError as error:
        raise FormatError(path, "", "is missing") from error
    except OSError as error:
        raise FormatError(path, "", f"cannot read: {error.strerror or error}") from error
    except UnicodeDecodeError as error:
        raise FormatError(path, "", f"not UTF-8: {error.reason} at byte {error.start}") from error


def _read_each[T](
    directory: Path, suffix: str, parse: Callable[[object, Path], T]
) -> tuple[dict[str, T], list[Problem]]:
    """Every `<key><suffix>` file in `directory`, parsed by key, and an `unreadable` problem for each that did not."""
    parsed: dict[str, T] = {}
    problems: list[Problem] = []
    for file in sorted(directory.glob(f"*{suffix}")):
        try:
            parsed[file.name.removesuffix(suffix)] = parse(load_json(file), file)
        except FormatError as error:
            problems.append(_unreadable(file.name, error))
    return parsed, problems


def _unreadable(where: str, error: FormatError) -> Problem:
    detail = f"{error.field}: {error.reason}" if error.field else error.reason
    return Problem(rule="unreadable", where=where, detail=detail)


def _write_file(path: Path, content: bytes) -> None:
    """Write `path` whole: a reader sees the file before or after, never a part of it."""
    staging = path.with_name(f".{path.name}.tmp")
    staging.write_bytes(content)
    staging.replace(path)


def _write_whole(target: Path, copies: Iterable[Copy], written: Mapping[str, bytes]) -> None:
    """Build directory `target` from `copies` and the `written` files, in a staging directory beside it that is then
    renamed into place. Raises `OSError`, leaving nothing behind."""
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{target.name}.", dir=target.parent))
    try:
        for copy in copies:
            destination = staging / copy.to
            destination.parent.mkdir(parents=True, exist_ok=True)
            if copy.source.is_dir():
                shutil.copytree(copy.source, destination)
            else:
                shutil.copy2(copy.source, destination)
        for name, content in written.items():
            (staging / name).parent.mkdir(parents=True, exist_ok=True)
            (staging / name).write_bytes(content)
        staging.rename(target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _natural(name: str) -> tuple[tuple[int, str], ...]:
    """A sort key that orders the digit runs in `name` by value. `re.split` keeps them at the odd places, so two keys
    compare like with like."""
    return tuple((int(part), part) if part.isdigit() else (0, part) for part in re.split(r"(\d+)", name))


def _name(name: str, what: str) -> str:
    if not NAME.fullmatch(name):
        raise StoreError(f"{name!r} cannot be a {what}'s name: it must be {NAME_SHAPE}")
    return name


def _planned_files(plan: SetPlan) -> list[tuple[str, str]]:
    """Each file of the answer key `plan` would write, as `content_hash` counts them: no clone's."""
    files = [(name, hashlib.sha256(_render_json(value)).hexdigest()) for name, value in plan.documents.items()]
    for copy in plan.copies:
        if _in_repos(str(copy.to)):
            continue
        if copy.source.is_dir():
            files += [(relative, _file_hash(file)) for relative, file in _files(copy.source, copy.to)]
        else:
            files.append((str(copy.to), _file_hash(copy.source)))
    return files


def _in_repos(relative: str) -> bool:
    return PurePosixPath(relative).parts[0] == REPOS


def _files(root: Path, under: PurePosixPath) -> list[tuple[str, Path]]:
    """Every file below `root`, each with its path below `root` placed under `under`."""
    return [
        (str(under / (directory / name).relative_to(root).as_posix()), directory / name)
        for directory, _, names in root.walk()
        for name in names
    ]


def _tree_hash(files: Iterable[tuple[str, str]]) -> str:
    digest = hashlib.sha256()
    for relative, file_digest in sorted(files):
        digest.update(f"{file_digest}  {relative}\n".encode())
    return digest.hexdigest()


def _file_hash(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _render_json(value: Mapping[str, object]) -> bytes:
    return (json.dumps({"schema_version": SCHEMA_VERSION, **value}, indent=2, ensure_ascii=False) + "\n").encode()


def _manifest_json(manifest: RunManifest) -> dict[str, object]:
    value: dict[str, object] = {
        "sets": [{"id": covered.id, "content_hash": covered.content_hash} for covered in manifest.sets],
        "ran": _facts_json(manifest.facts),
    }
    if manifest.step_bound is not None:
        value["step_bound"] = manifest.step_bound
    return value


def _facts_json(facts: RunFacts) -> dict[str, object]:
    return {
        "arm": facts.arm,
        "arm_sha256": facts.arm_sha256,
        "role": facts.role,
        "brief": facts.brief,
        "host": facts.host,
        "opencode": facts.opencode,
        "claude": facts.claude,
        "omh": host_rules.omh_json(facts.omh),
        "config_sha256": facts.config_sha256,
        "agent": facts.agent,
        "model": facts.model,
        "system_sha256": facts.system_sha256,
        "tool_commit": facts.tool_commit,
        "started": facts.started.isoformat(),
    }


def _findings_json(findings: Findings, diagnostics: Mapping[str, JsonValue]) -> dict[str, object]:
    value: dict[str, object] = {"outcome": findings.outcome}
    if findings.findings is not None:
        value["findings"] = [
            {"id": found.id, "statement": found.statement, "where": list(found.where)}
            | ({"severity": found.severity} if found.severity is not None else {})
            for found in findings.findings
        ]
    value |= {
        "raw": findings.raw,
        "cost_usd": findings.cost_usd,
        "list_cost_usd": findings.list_cost_usd,
        "tokens_in": findings.tokens_in,
        "tokens_out": findings.tokens_out,
        "steps": findings.steps,
        "seconds": findings.seconds,
        "leak_paths": list(findings.leak_paths),
    }
    return {key: held for key, held in value.items() if held is not None} | dict(diagnostics)


def _render_set_info(info: SetInfo) -> str:
    provenance = info.provenance
    return "\n".join(
        [
            SET_HEADER,
            f"description = {_toml_string(info.description)}",
            "",
            "[provenance]",
            f"kind = {_toml_string(provenance.kind)}",
            f"source = {_toml_string(provenance.source)}",
            f"imported = {provenance.imported.isoformat()}",
            f"source_hash = {_toml_string(provenance.source_hash)}",
            "",
            _render_policy(info.policy),
        ]
    )


def _render_policy(policy: Policy) -> str:
    lists = {"fixer_sources": policy.fixer_sources, "detectable_from": policy.detectable_from}
    return "[policy]\n" + "".join(f"{key} = [{', '.join(map(_toml_string, held))}]\n" for key, held in lists.items())


def _render_calls(calls: Calls) -> str:
    lines: list[str] = [CALLS_HEADER.rstrip("\n")]
    previous = None
    for (key, defect_id), call in sorted(calls.items()):
        if key != previous:
            lines += ["", f"[{_toml_string(key)}]"]
            previous = key
        lines.append(f"{_toml_string(defect_id)} = {_toml_string(call)}")
    return "\n".join(lines) + "\n"


def _render_spot_calls(round_id: str, calibration_id: str, calibration: Calibration) -> str:
    header = SPOT_CALLS_HEADER.format(by=calibration.by, calibration=calibration_id, round=round_id)
    tables = [f'[{".".join(map(_toml_string, spot))}]\ngrade = ""\nwhy = ""' for spot in calibration.spots]
    return "\n\n".join([header.rstrip("\n"), *tables]) + "\n"


def _toml_string(value: str) -> str:
    """`value` as a TOML basic string. JSON's escapes are TOML's too, but TOML also requires DEL escaped."""
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _round_manifest_json(manifest: RoundManifest) -> dict[str, object]:
    return {
        "runs": list(manifest.runs),
        "sets": [{"id": covered.id, "content_hash": covered.content_hash} for covered in manifest.sets],
        "matchers": list(manifest.matchers),
        "prepped": manifest.prepped.isoformat(),
        "tool_commit": manifest.tool_commit,
    }


def _calibration_json(calibration: Calibration) -> dict[str, object]:
    sample = calibration.sample
    return {
        "by": calibration.by,
        **(
            {"splits": [{"matchers": list(pair)} for pair in calibration.splits]}
            if sample is None
            else {"sample": {"matchers": list(sample.matchers), "size": sample.size, "seed": sample.seed}}
        ),
        "spots": [{"key": key, "side": side, "defect": defect} for key, side, defect in calibration.spots],
        "drawn": calibration.drawn.isoformat(),
        "tool_commit": calibration.tool_commit,
    }


def _assignment_json(assignment: Assignment) -> dict[str, object]:
    return {"seed": assignment.seed, "sides": {key: dict(sides) for key, sides in assignment.sides.items()}}


def _bundle_json(bundle: Bundle) -> dict[str, object]:
    return {
        "key": bundle.key,
        "defects": [
            {
                "id": defect.id,
                "statement": defect.statement,
                "where": list(defect.where),
                "class": defect.class_,
                "severity": defect.severity,
                "evidence": defect.evidence,
            }
            for defect in bundle.defects
        ],
        "sides": [
            {"side": side.side}
            | ({"findings": [_finding_json(found) for found in side.findings]} if side.findings is not None else {})
            | ({"raw": side.raw} if side.findings is None else {})
            | ({"note": side.note} if side.note else {})
            for side in bundle.sides
        ],
    }


def _finding_json(finding: Finding) -> dict[str, object]:
    value: dict[str, object] = {"id": finding.id, "statement": finding.statement, "where": list(finding.where)}
    return value | ({"severity": finding.severity} if finding.severity is not None else {})


def _match_json(match: Match) -> dict[str, object]:
    return {
        "defects": [
            {"id": grade.id, "verdict": grade.verdict, "findings": list(grade.findings), "note": grade.note}
            for grade in match.defects
        ],
        "extra": [
            {"finding": extra.finding, "note": extra.note, "assessment": extra.assessment, "why": extra.why}
            for extra in match.extra
        ],
    }


def _verdict_json(verdict: Verdict) -> dict[str, object]:
    return {"sides": [{"side": entry.side, **_match_json(entry.match)} for entry in verdict.sides]}


def _matcher_json(record: MatcherRecord) -> dict[str, object]:
    return {
        "model": record.model,
        "claude": record.claude,
        "prompt_sha256": record.prompt_sha256,
        "schema_sha256": record.schema_sha256,
    }


def _attempt_json(attempt: Attempt) -> dict[str, object]:
    value: dict[str, object] = {
        "outcome": attempt.outcome,
        "detail": attempt.detail,
        "seconds": round(attempt.seconds, 3),
        "cost_usd": attempt.cost_usd,
        "turns": attempt.turns,
        "session": attempt.session,
        "models": list(attempt.models),
    }
    if attempt.problems:
        value["problems"] = list(attempt.problems)
    if attempt.output is not None:
        value["output"] = attempt.output
    return value


def _settlement_json(settlement: Settlement) -> dict[str, object]:
    return {
        "key": settlement.key,
        "side": settlement.side,
        "defect": settlement.defect,
        "grades": list(settlement.grades),
        "final": settlement.final,
        "by": settlement.by,
        "settled_by": settlement.settled_by,
        "why": settlement.why,
    }


def _applied_json(applied: Applied) -> dict[str, object]:
    return {
        "matchers": list(applied.matchers),
        "applied": applied.applied.isoformat(),
        "settled": applied.settled,
        "unsettled": applied.unsettled,
    }
