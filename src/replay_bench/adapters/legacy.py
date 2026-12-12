"""The one-shot importers from the replay kits this tool replaces. Each reads a frozen kit and returns the plan a
`store` import writes: none writes anything, and none opens a kit's file for writing.

`plan` reads a kit's answer key into the `store.SetPlan` that `store.import_set` writes, in either kit's shape:

- `verifier-replay`: a kit holding `items/<key>/` and `repos/`. An item with no `labels.json` was never labelled, as it
  has no after-commits, and is skipped. `ambiguous.md`'s last column holds the maintainer's calls. A fix counts
  whoever made it.
- `2590-replay`: a kit whose `items/<key>/item.json` each re-derive an item of the read beside it, at
  `../2503-w3/read/`, which holds the labels, diffs, fixes and bare clones. Only the maintainer's fixes count.

`plan_run` reads one run of either kit into the `store.RunPlan` that `store.import_run` writes. Both kits lay a run
out alike: `runs/<run>/` holds each item's `<key>.findings.json`, `.match.json`, `.events.jsonl` and `.prompt.md`,
and the kit's `meta.json`.
"""

from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Literal, assert_never, get_args

from replay_bench.adapters.store import (
    FINDINGS_SUFFIX,
    ITEM_FILE,
    ITEMS,
    LABELS_FILE,
    MATCH_SUFFIX,
    REPOS,
    Copy,
    RunPlan,
    SetPlan,
    load_json,
    repo_name,
)
from replay_bench.domain.model import CALLS, COMMIT_SOURCES, Call, Findings, Match, Policy
from replay_bench.domain.parse import FormatError, parse_findings, parse_item, parse_match

type SourceKind = Literal["verifier-replay", "2590-replay"]

SOURCE_KINDS: tuple[SourceKind, ...] = get_args(SourceKind.__value__)

LABELLED_FILES = (LABELS_FILE, "pre-review.diff", "fixes")
"""What an item takes from the directory it was labelled in, beside its `item.json`."""

AMBIGUOUS = "ambiguous.md"
AMBIGUOUS_CELLS = 8
"""The cells of an `ambiguous.md` table row; the last is the call."""

RUN_EVIDENCE = (".events.jsonl", ".prompt.md")
"""What a kit kept of an item's run beside its findings: the event stream and the brief. Taken where they are there."""
KIT_RECORD = "meta.json"
"""A kit run's own record of how it ran: its model, host and notes, in prose. Taken as it is, and never read."""

LABELLED_READ = PurePosixPath("2503-w3", "read")
"""Where the `2590-replay` kit's labels live, relative to the kit's parent, as the kit's `bin/score.py` finds them."""

DESCRIPTIONS: dict[SourceKind, str] = {
    "verifier-replay": "PRs at the review boundary, briefed with every quest; a fix counts whoever made it.",
    "2590-replay": "PRs at the review boundary, briefed with the opening quest and each issue as it stood then; only "
    "the maintainer's fixes count.",
}


class SourceError(Exception):
    """A kit that cannot be imported as it stands. The message names the file."""


def plan(kind: SourceKind, source: Path) -> SetPlan:
    """Read the kit of `kind` at `source`, an absolute path, into the set it would make. Raises `SourceError`."""
    match kind:
        case "verifier-replay":
            return _verifier_replay(source)
        case "2590-replay":
            return _opening_quests(source)
        case _:
            assert_never(kind)


def plan_run(source: Path, keys: Iterable[str]) -> RunPlan:
    """Read the kit run directory at `source`, an absolute path, for the items `keys`: each one's findings, their
    evidence, and the grades the kit last applied to it. An item with no findings or no grades is left out, for
    `checks.check_graded` to report. Raises `SourceError` for a file that does not parse."""
    files: list[Copy] = []
    grades: list[Copy] = []
    findings: dict[str, Findings] = {}
    matches: dict[str, Match] = {}
    for key in keys:
        found, graded = source / f"{key}{FINDINGS_SUFFIX}", source / f"{key}{MATCH_SUFFIX}"
        if found.is_file():
            findings[key] = _parsed(parse_findings, found)
        if graded.is_file():
            matches[key] = _parsed(parse_match, graded)
            grades.append(_taken(graded))
        files += [
            _taken(path) for path in (found, *(source / f"{key}{kept}" for kept in RUN_EVIDENCE)) if path.is_file()
        ]
    if (source / KIT_RECORD).is_file():
        files.append(_taken(source / KIT_RECORD))
    taken = {copy.source.name for copy in (*files, *grades)}
    left = sorted(
        f"{path.name}/" if path.is_dir() else path.name for path in source.iterdir() if path.name not in taken
    )
    return RunPlan(
        source=source,
        files=tuple(files),
        grades=tuple(grades),
        findings=MappingProxyType(findings),
        matches=MappingProxyType(matches),
        left=tuple(left),
    )


def _taken(path: Path) -> Copy:
    return Copy(PurePosixPath(path.name), path)


def _verifier_replay(source: Path) -> SetPlan:
    copies: list[Copy] = []
    skipped: list[str] = []
    repos: set[str] = set()
    for directory in _item_dirs(source / ITEMS):
        if not (directory / LABELS_FILE).is_file():
            skipped.append(directory.name)
            continue
        copies += _item_copies(directory / ITEM_FILE, directory, repos)
    return SetPlan(
        kind="verifier-replay",
        source=source,
        description=DESCRIPTIONS["verifier-replay"],
        policy=Policy(fixer_sources=COMMIT_SOURCES),
        calls=_ambiguous_calls(source / AMBIGUOUS),
        copies=(*copies, *_repo_copies(source / REPOS, repos)),
        skipped=tuple(skipped),
    )


def _opening_quests(source: Path) -> SetPlan:
    labelled = source.parent / LABELLED_READ
    copies: list[Copy] = []
    repos: set[str] = set()
    for directory in _item_dirs(source / ITEMS):
        copies += _item_copies(directory / ITEM_FILE, labelled / ITEMS / directory.name, repos)
    return SetPlan(
        kind="2590-replay",
        source=source,
        description=DESCRIPTIONS["2590-replay"],
        policy=Policy(fixer_sources=("maintainer",)),
        calls={},
        copies=(*copies, *_repo_copies(labelled / REPOS, repos)),
    )


def _item_dirs(items: Path) -> list[Path]:
    if not items.is_dir():
        raise SourceError(f"{items}: missing, so the kit holds no items")
    return sorted(path for path in items.iterdir() if path.is_dir())


def _item_copies(item_file: Path, labelled: Path, repos: set[str]) -> list[Copy]:
    """The copies of one item, named by its directory; adds the item's repo to `repos`."""
    repos.add(repo_name(_parsed(parse_item, item_file)))
    at = PurePosixPath(ITEMS, item_file.parent.name)
    return [Copy(at / ITEM_FILE, item_file), *(Copy(at / name, _existing(labelled / name)) for name in LABELLED_FILES)]


def _repo_copies(directory: Path, names: Iterable[str]) -> list[Copy]:
    return [Copy(PurePosixPath(REPOS, f"{name}.git"), _existing(directory / f"{name}.git")) for name in sorted(names)]


def _existing(path: Path) -> Path:
    if not path.exists():
        raise SourceError(f"{path}: missing")
    return path


def _parsed[T](parse: Callable[[object, Path], T], path: Path) -> T:
    try:
        return parse(load_json(path), path)
    except FormatError as error:
        raise SourceError(str(error)) from error


def _ambiguous_calls(path: Path) -> dict[tuple[str, str], Call]:
    """The calls in `ambiguous.md`'s last column, from each table row of eight cells, as the kit's scorer reads them.
    The scorer skips any other text in that column; this refuses it, so a misspelt call is not silently uncalled.
    Without the file no call was made."""
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise SourceError(f"{path}: cannot read: {error}") from error
    calls: dict[tuple[str, str], Call] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) != AMBIGUOUS_CELLS or cells[-1] in ("", "Call") or set(cells[-1]) <= set("-:"):
            continue  # prose, the header row, the separator row, or a row not called yet
        call = next((option for option in CALLS if option == cells[-1]), None)
        if call is None:
            raise SourceError(f"{path}:{number}: {cells[-1]!r} is not a call: give keep, drop or out")
        calls[cells[0], cells[1]] = call
    return calls
