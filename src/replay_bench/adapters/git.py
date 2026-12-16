"""Git, through `proc`: read-only questions to a set's bare clones, the checkout this tool runs from, and the local
clones a host stages omh from and a set's import takes its bare clones from, neither of which is ever written.

Git runs without the maintainer's global or system config, so no hook path, alias or credential helper set there can
act on a set's copy.
"""

import os
import re
from collections.abc import Iterable
from pathlib import Path

from replay_bench.adapters import proc

GIT_TIMEOUT_S = 30.0
"""Each question is a local object lookup, done in milliseconds; the bound only stops a wedged git."""
ARCHIVE_TIMEOUT_S = 120.0
"""`git archive` writes a commit's whole tree: about a second for omh's; the bound only stops a wedged git."""
CLONE_TIMEOUT_S = 600.0
"""A local clone packs one branch's whole history, with no network."""

GIT_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}

OBJECT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
"""A full SHA-1 or SHA-256 object id, matched whole."""


class NotARepository(Exception):
    """A path that holds no git repository."""


class GitError(Exception):
    """A git command that exited with an error. The message holds git's own."""


def missing_commits(git_dir: Path, oids: Iterable[str]) -> list[str]:
    """The `oids` that name no commit in the repository at `git_dir`, in the order given. A value that is not a full
    object id counts as missing without asking git, where it could read as an option.

    Raises:
        NotARepository: `git_dir` holds no repository.
        proc.ProcError: git cannot be started, or a lookup ran past its bound.
    """
    if not git_dir.is_dir() or _git(git_dir, "rev-parse", "--git-dir").returncode != 0:
        raise NotARepository(f"{git_dir}: not a git repository")
    return [
        oid
        for oid in oids
        if not OBJECT_ID.fullmatch(oid) or _git(git_dir, "cat-file", "-e", f"{oid}^{{commit}}").returncode != 0
    ]


def contains(git_dir: Path, head: str, oid: str) -> bool:
    """Whether commit `oid` is `head` or one of its ancestors, in the repository at `git_dir`, which holds both.

    Raises:
        proc.ProcError: git cannot be started, or ran past its bound.
    """
    return _git(git_dir, "merge-base", "--is-ancestor", oid, head).returncode == 0


def clone_branch(source: Path, branch: str, to: Path) -> None:
    """Clone `branch` of the local repository at `source`, bare, to `to`. Only its own history goes in: `source` may
    hold branches that were never pushed, and `--no-local` keeps git from copying their objects along.

    Raises:
        NotARepository: `source` holds no repository.
        GitError: git refused, as for a branch `source` does not hold.
        proc.ProcError: git cannot be started, or ran past its bound.
    """
    if not source.is_dir() or _git_in(source, "rev-parse", "--git-dir").returncode != 0:
        raise NotARepository(f"{source}: not a git repository")
    argv = ["git", "clone", "--quiet", "--bare", "--no-local", "--no-tags", "--single-branch", f"--branch={branch}"]
    done = proc.run([*argv, "--", str(source), str(to)], timeout_s=CLONE_TIMEOUT_S, env=GIT_ENV)
    if done.returncode != 0:
        raise GitError(f"git clone of {branch} from {source} exited {done.returncode}: {done.stderr.strip()}")


def top_level(git_dir: Path, oid: str) -> frozenset[str] | None:
    """The names at the top of the tree of commit `oid` in the repository at `git_dir`; None where it holds no such
    commit. A value that is not a full object id is none, without asking git, where it could read as an option.

    Raises:
        proc.ProcError: git cannot be started, or ran past its bound.
    """
    if not OBJECT_ID.fullmatch(oid):
        return None
    done = _git(git_dir, "ls-tree", "--name-only", "-z", oid)
    return frozenset(name for name in done.stdout.split("\0") if name) if done.returncode == 0 else None


def head_commit(directory: Path) -> str | None:
    """The commit checked out in the work tree that holds `directory`; None outside a work tree.

    Raises:
        proc.ProcError: git cannot be started, or ran past its bound.
    """
    done = _git_in(directory, "rev-parse", "HEAD")
    commit = done.stdout.strip()
    return commit if done.returncode == 0 and OBJECT_ID.fullmatch(commit) else None


def has_commit(repo: Path, oid: str) -> bool:
    """Whether the repository at `repo`, a clone with a work tree or a bare one, holds commit `oid`. A value that is not
    a full object id names none, without asking git, where it could read as an option.

    Raises:
        NotARepository: `repo` holds no repository.
        proc.ProcError: git cannot be started, or a lookup ran past its bound.
    """
    if not repo.is_dir() or _git_in(repo, "rev-parse", "--git-dir").returncode != 0:
        raise NotARepository(f"{repo}: not a git repository")
    return bool(OBJECT_ID.fullmatch(oid)) and _git_in(repo, "cat-file", "-e", f"{oid}^{{commit}}").returncode == 0


def archive(repo: Path, oid: str, output: Path) -> None:
    """Write the tree of commit `oid` of the repository at `repo` to `output`, as a tar: the files the commit tracks,
    with no `.git`, whatever the clone's work tree holds.

    Raises:
        GitError: `oid` is not a full object id, or git refused, as for a commit the repository does not hold.
        proc.ProcError: git cannot be started, or ran past its bound.
    """
    if not OBJECT_ID.fullmatch(oid):
        raise GitError(f"{oid!r} is not a full commit id")
    done = _git_in(repo, "archive", "--format=tar", f"--output={output}", oid, timeout_s=ARCHIVE_TIMEOUT_S)
    if done.returncode != 0:
        raise GitError(f"git archive of commit {oid[:12]} in {repo} exited {done.returncode}: {done.stderr.strip()}")


def _git(git_dir: Path, *args: str) -> proc.Completed:
    return proc.run(["git", f"--git-dir={git_dir}", *args], timeout_s=GIT_TIMEOUT_S, env=GIT_ENV)


def _git_in(directory: Path, *args: str, timeout_s: float = GIT_TIMEOUT_S) -> proc.Completed:
    """Git, in the repository that holds `directory`."""
    return proc.run(["git", "-C", str(directory), *args], timeout_s=timeout_s, env=GIT_ENV)
