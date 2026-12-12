"""Read-only questions to git, asked through `proc`: of a set's bare clones, and of the checkout this tool runs from.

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

GIT_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}

OBJECT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
"""A full SHA-1 or SHA-256 object id, matched whole."""


class NotARepository(Exception):
    """A path that holds no git repository."""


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
    done = proc.run(["git", "-C", str(directory), "rev-parse", "HEAD"], timeout_s=GIT_TIMEOUT_S, env=GIT_ENV)
    commit = done.stdout.strip()
    return commit if done.returncode == 0 and OBJECT_ID.fullmatch(commit) else None


def _git(git_dir: Path, *args: str) -> proc.Completed:
    return proc.run(["git", f"--git-dir={git_dir}", *args], timeout_s=GIT_TIMEOUT_S, env=GIT_ENV)
