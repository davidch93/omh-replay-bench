"""A fresh repository for each item a run runs, under its host's `work/`, holding only what the replayed role could
see: the history up to `pre_review_head` and nothing later, branch `head_ref` checked out there, `base_ref` at
`fetch_base`, and the environment synced with `uv sync --frozen --all-extras` where the tree holds a `uv.lock`, as the
field checkout had its environment. A matcher's checkout is the same tree, with no environment: it only reads.
"""

import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from replay_bench.adapters import proc
from replay_bench.adapters.git import GIT_ENV
from replay_bench.domain.model import Item

GIT_TIMEOUT_S = 300.0
"""Each step is local, the fetch of a whole history from a bare clone on the same disk the longest."""
SYNC_TIMEOUT_S = 900.0
"""A cold sync downloads every wheel the lock names; a warm cache makes it seconds."""


class CheckoutError(Exception):
    """A checkout that could not be made, or is not clean once made: its item cannot run as it was reviewed."""


@dataclass(frozen=True, slots=True)
class Checkout:
    path: Path
    synced: bool
    """Whether its environment was synced: the tree holds a `uv.lock`, and an environment was asked for."""


def make(bare: Path, item: Item, path: Path, *, sync_env: Mapping[str, str] | None) -> Checkout:
    """Make `item`'s checkout at `path`, from the bare clone `bare`, replacing whatever is there. `sync_env` is the
    host's environment, which `uv sync` runs in, as the role's own commands do; None syncs nothing.

    Raises:
        CheckoutError: a step exited non-zero, or the checkout is not clean.
        proc.ProcError: git or uv cannot be started, or a step ran past its bound.
    """
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True)
    _git(path, "init", "-q")
    _git(path, "fetch", "-q", "--no-tags", str(bare), item.pre_review_head)
    _git(path, "checkout", "-q", "-B", item.head_ref, item.pre_review_head)
    if item.base_ref != item.head_ref:
        _git(path, "branch", "-f", item.base_ref, item.fetch_base)
    synced = sync_env is not None and (path / "uv.lock").is_file()
    if synced:
        done = proc.run(["uv", "sync", "--frozen", "--all-extras"], timeout_s=SYNC_TIMEOUT_S, env=sync_env, cwd=path)
        if done.returncode != 0:
            raise CheckoutError(f"uv sync exited {done.returncode}: {_tail(done.stderr)}")
    if status := _git(path, "status", "--porcelain").stdout.strip():
        raise CheckoutError(f"the checkout is not clean: {_tail(status)}")
    return Checkout(path=path, synced=synced)


def current(path: Path, item: Item) -> bool:
    """Whether `path` holds `item`'s checkout as `make` leaves one, with no environment: its own repository, at
    `pre_review_head`, clean. A matcher's checkout is made once and read by every matcher of every round.

    Raises:
        proc.ProcError: git cannot be started, or a step ran past its bound.
    """
    if not (path / ".git").is_dir():
        return False
    head = proc.run(["git", "-C", str(path), "rev-parse", "HEAD"], timeout_s=GIT_TIMEOUT_S, env=GIT_ENV)
    if head.returncode != 0 or head.stdout.strip() != item.pre_review_head:
        return False
    status = proc.run(["git", "-C", str(path), "status", "--porcelain"], timeout_s=GIT_TIMEOUT_S, env=GIT_ENV)
    return status.returncode == 0 and not status.stdout.strip()


def _git(path: Path, *args: str) -> proc.Completed:
    done = proc.run(["git", "-C", str(path), *args], timeout_s=GIT_TIMEOUT_S, env=GIT_ENV)
    if done.returncode != 0:
        raise CheckoutError(f"git {args[0]} exited {done.returncode}: {_tail(done.stderr)}")
    return done


def _tail(text: str, lines: int = 5) -> str:
    return " | ".join(text.strip().splitlines()[-lines:]) or "(no output)"
