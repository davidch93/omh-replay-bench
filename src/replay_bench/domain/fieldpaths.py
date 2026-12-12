"""Field paths in what a role reads and does: a brief points the field checkout's paths at the replay checkout, the
run refuses a brief that still names a tree the replay checkout cannot serve, the leak audit flags a tool call that
names a field root, the data root or the corpora directory, and a tool call that reached the item's own tree, which
holds the fix the item is keyed on, keeps the item from being scored.

A brief names the tree its field quest worked in: the item's repo or one of its worktrees, in any of these shapes.
- `<repo>`, the repo's field checkout: under one of the config's field roots by its repo's last path segment, or, in
  the first set, the item's own recorded `directory`;
- `<repo>-<suffix>`, a worktree beside it;
- `<tmp>/opencode/<name>`, an OpenCode worktree under this machine's temp directory: the field's host ran on this
  machine as this user;
- `<tree>/.claude/worktrees/<name>`, a worktree inside any of those.
"""

import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from pathlib import PurePath, PurePosixPath

from replay_bench.domain.model import Item, ToolCall

SEGMENT = r"(?:[\w-]|\.(?=[\w-]))+"
"""A path segment's name as a brief writes it: word characters, `-`, and a `.` the name goes on past, so a `.` that ends
a sentence is not part of the path."""
CONTINUES = r"[\w-]|\.[\w-]"
"""What, right after a path, carries its last segment on into a longer name."""
STARTS = r"(?<![\w.-])"
"""Where a path starts: after no name character, so a path that only ends as a field path does is not taken for one."""
TEMP_ROOT = rf"{STARTS}(?:/private)?(?:/var/folders/[^/\s]+/[^/\s]+/T|/var/tmp|/tmp)"
"""Any machine's temp directory: macOS's per-user one or a shared one, each also in its `/private` form. An OpenCode
worktree the rewrite leaves under one was the field host's, under another `TMPDIR` than the run's."""
HOLDER_ENDS = rf"/?(?!{CONTINUES}|/)"
"""Where a directory that holds the item's tree ends: a path that goes on into it names some other directory."""
NOTHING = re.compile(r"(?!)")


@dataclass(frozen=True, slots=True)
class Tree:
    """An item's field tree, read off a tool call in any case: a path differing only in case names the same directory
    on a case-insensitive file system."""

    paths: re.Pattern[str]
    """A path of the tree in any of the shapes the module names, whole."""
    holders: re.Pattern[str]
    """A directory that holds such a path, named whole: the directory a field checkout is in, the temp directory's
    `opencode`, or any directory above either but the file system's root, which a shell command names as a bare `/`
    for other reasons."""


def rewrite(text: str, item: Item, checkout: PurePath, roots: Sequence[PurePath], temp_dirs: Sequence[PurePath]) -> str:
    """`text` with each path of `item`'s field tree, in any of the shapes the module names, replaced by `checkout`.
    A path is replaced only whole, from its first segment to the end of its last."""
    pattern = _paths(item, roots, temp_dirs)
    return text if pattern is None else re.sub(pattern, lambda _: str(checkout), text)


def tree(item: Item, roots: Sequence[PurePath], temp_dirs: Sequence[PurePath]) -> Tree:
    """`item`'s field tree, as `rewrite` reads it from the same `roots` and `temp_dirs`."""
    tops = [PurePosixPath(repo).parent for repo in _repos(item, roots)]
    tops += [PurePosixPath(f"{temp}/opencode") for temp in temp_dirs]
    holders = {str(path) for top in tops for path in (top, *top.parents) if path != path.parent}
    named = "|".join(re.escape(holder) for holder in sorted(holders, key=lambda holder: (-len(holder), holder)))
    paths = _paths(item, roots, temp_dirs)
    return Tree(
        paths=re.compile(paths, re.IGNORECASE) if paths else NOTHING,
        holders=re.compile(rf"{STARTS}(?:{named}){HOLDER_ENDS}", re.IGNORECASE) if named else NOTHING,
    )


def reached(tree: Tree, call: ToolCall) -> str | None:
    """The path of `tree` that `call` reached: one where it reads, or one its output names where it reads in a
    directory that holds one, as a search from the home directory or a field root does. None for any other call: one
    that reads inside the replay checkout, whatever its output quotes or its search pattern names, and one into
    another repo or a library: counted, such a call would hold its item owed on every resume, as its role would make
    it again."""
    if found := tree.paths.search(call.reads):
        return found[0]
    if tree.holders.search(call.reads) and (found := tree.paths.search(call.output)):
        return found[0]
    return None


def _repos(item: Item, roots: Sequence[PurePath]) -> set[str]:
    """Where `item`'s repo is checked out in the field: its recorded `directory`, and its name under each root."""
    name = PurePosixPath(item.repo).name
    return ({item.directory} if item.directory else set()) | {f"{root}/{name}" for root in roots}


def _paths(item: Item, roots: Sequence[PurePath], temp_dirs: Sequence[PurePath]) -> str | None:
    """The pattern of a path of `item`'s field tree, whole; None where nothing names one. Where one repo path is a
    prefix of another, the longer is tried first, so a path into the nested one is taken whole."""
    repos = sorted(_repos(item, roots), key=lambda repo: (-len(repo), repo))
    trees = [re.escape(repo) + f"(?:-{SEGMENT})?" for repo in repos]
    trees += [re.escape(f"{temp}/opencode/") + SEGMENT for temp in temp_dirs]
    if not trees:
        return None
    return rf"{STARTS}(?:{'|'.join(trees)})(?:/\.claude/worktrees/{SEGMENT})?(?!{CONTINUES})"


def unserved(brief: str, checkout: PurePath, tree: Collection[str]) -> list[str]:
    """The paths `brief` names that `checkout` cannot serve, in their order, each once: the checkout's path run on into
    a longer name, a path into it whose first component is not one of `tree`, the names at the top of the item's tree,
    and an OpenCode worktree under any temp directory. Each is a tree of the field's that the rewrite left unmapped,
    which the role would find missing."""
    into = rf"{re.escape(str(checkout))}(?:(?={CONTINUES}){SEGMENT}|/({SEGMENT}))"
    found = re.finditer(rf"{into}|{TEMP_ROOT}/opencode/{SEGMENT}", brief)
    return list(dict.fromkeys(match[0] for match in found if match[1] is None or match[1] not in tree))


def needles(roots: Iterable[PurePath], data_root: PurePath, corpora: str) -> tuple[str, ...]:
    """What no brief and no tool call may name: each field root, the data root and the corpora directory's name."""
    return (*(str(root) for root in roots), str(data_root), corpora)


def named(text: str, searched: Iterable[str]) -> list[str]:
    """The `searched` names `text` holds, in their order, matched case-insensitively: a path differing only in case
    names the same directory on a case-insensitive file system."""
    folded = text.casefold()
    return [needle for needle in searched if needle.casefold() in folded]
