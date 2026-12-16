"""A corpus, read as the set `store.import_set` writes. A corpus is a set's hand-written source, kept in this repo under
`corpus/<set>/` and laid out as the set is, in TOML:

- `set.toml`: the set's description and `[policy]`;
- `items/<key>/item.toml` and `items/<key>/labels.toml`: the fields of the set's `item.json` and `labels.json`.

It holds no code of the repos its items name: the import clones each one from the maintainer's own clone of it.
"""

from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from replay_bench.adapters import git, store
from replay_bench.domain.model import Item
from replay_bench.domain.parse import parse_corpus_info, parse_item, parse_labels

ITEM_FILE = "item.toml"
LABELS_FILE = "labels.toml"


class CorpusError(Exception):
    """A corpus no set can be made of as it stands, or a repo it names that cannot be cloned here."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Corpus:
    """A corpus as read: what its import would write, and its items for the checks that come before."""

    plan: store.SetPlan
    entries: tuple[store.Entry, ...]


def read(source: Path, roots: tuple[Path, ...], clones: Path) -> Corpus:
    """The corpus at `source`, with a bare clone of each repo its items name made in `clones`. A repo is cloned from
    `<root>/<its name>` under the first of `roots`, the config's field roots, that holds one.

    Raises:
        CorpusError: the corpus holds no item, its items name two repos or branches a set keeps under one name, or a
            repo cannot be cloned.
        FormatError: a file is missing or does not fit its shape.
        proc.ProcError: git cannot be started, or ran past its bound.
    """
    info = source / store.SET_FILE
    description, policy = parse_corpus_info(store.load_toml(info), info)
    documents: dict[str, dict[str, object]] = {}
    entries: list[store.Entry] = []
    for directory in sorted((source / store.ITEMS).glob("*/")):
        item_file, labels_file = directory / ITEM_FILE, directory / LABELS_FILE
        item_value, labels_value = store.load_toml(item_file), store.load_toml(labels_file)
        item, labels = parse_item(item_value, item_file), parse_labels(labels_value, labels_file)
        entries.append(store.Entry(key=directory.name, item=item, labels=labels))
        held = f"{store.ITEMS}/{directory.name}"
        documents[f"{held}/{store.ITEM_FILE}"] = dict(item_value)
        documents[f"{held}/{store.LABELS_FILE}"] = dict(labels_value)
    if not entries:
        raise CorpusError(f"{source} holds no item under {store.ITEMS}/")
    plan = store.SetPlan(
        kind="corpus",
        source=source,
        description=description,
        policy=policy,
        calls={},
        copies=tuple(_clones([entry.item for entry in entries], roots, clones)),
        documents=documents,
    )
    return Corpus(plan=plan, entries=tuple(entries))


def _clones(items: list[Item], roots: tuple[Path, ...], clones: Path) -> list[store.Copy]:
    branches: dict[str, str] = {}
    for item in items:
        name = store.repo_name(item)
        if branches.setdefault(name, item.base_ref) != item.base_ref:
            raise CorpusError(f"{item.key}: the set holds one branch of {name}, {branches[name]}, not {item.base_ref}")
    copies: list[store.Copy] = []
    for name, branch in branches.items():
        local = next((root / name for root in roots if (root / name).is_dir()), None)
        if local is None:
            raise CorpusError(f"no clone of {name} under the config's [fields] roots")
        clone = clones / f"{name}.git"
        try:
            git.clone_branch(local, branch, clone)
        except (git.NotARepository, git.GitError) as error:
            raise CorpusError(str(error)) from error
        copies.append(store.Copy(PurePosixPath(store.REPOS) / clone.name, clone))
    return copies
