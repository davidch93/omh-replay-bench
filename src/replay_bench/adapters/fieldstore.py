"""A dated field snapshot's OpenCode 2 store, read for the sessions its quests' `subagent` calls started, and never
written: the one module that opens one.

A snapshot is an `sqlite3 .backup` of a host store, whole without its log, so it is opened `immutable`: any other open
of a WAL-mode store, read-only too, creates a `-wal` and `-shm` beside it. An immutable open also ignores a `-wal`, so a
store whose `-wal` holds writes, in use or copied mid-write, is refused rather than read without them. An empty one,
as such an earlier open leaves, holds none.
"""

import contextlib
import hashlib
import json
import sqlite3
from collections.abc import Collection
from pathlib import Path, PurePath
from types import MappingProxyType

from replay_bench.domain.briefs import Searched
from replay_bench.domain.model import Dispatch
from replay_bench.domain.parse import FormatError, parse_dispatches


class FieldStoreError(Exception):
    """A store that cannot be read as an OpenCode 2 store."""


class NotASnapshot(Exception):
    """A store whose `-wal` holds writes: one in use, or copied while it was written, whose log an immutable open would
    leave unread."""


def search(store: Path, quests: Collection[str]) -> Searched:
    """Of `quests`, each one `store` holds a session of, with the dispatches its assistant messages made, in order.

    Raises:
        NotASnapshot: the store's `-wal` holds writes.
        FieldStoreError: the store is missing, or is not an OpenCode 2 store.
        FormatError: a message's JSON is not, or not in the host's shape.
    """
    wal = Path(f"{store}-wal")
    if wal.is_file() and wal.stat().st_size:
        raise NotASnapshot(f"{store}: its -wal holds writes, so it is in use or was copied mid-write: give a snapshot")
    held: dict[str, tuple[Dispatch, ...]] = {}
    try:
        with contextlib.closing(sqlite3.connect(f"{store.absolute().as_uri()}?mode=ro&immutable=1", uri=True)) as db:
            for quest in quests:
                if db.execute("SELECT 1 FROM session_v2 WHERE id = ?", (quest,)).fetchone() is None:
                    continue
                rows = db.execute(
                    "SELECT id, data FROM session_message WHERE session_id = ? AND type = 'assistant' ORDER BY seq",
                    (quest,),
                )
                held[quest] = tuple(
                    dispatch for message, data in rows for dispatch in _dispatches(store, message, data)
                )
    except sqlite3.Error as error:
        raise FieldStoreError(f"{store}: cannot read it as an OpenCode 2 store: {error}") from error
    return Searched(name=str(store), sha256=_sha256(store), quests=MappingProxyType(held))


def _dispatches(store: Path, message: str, data: str) -> tuple[Dispatch, ...]:
    where = PurePath(store, "session_message", message)
    try:
        value = json.loads(data)
    except json.JSONDecodeError as error:
        raise FormatError(where, "", f"not valid JSON: {error}") from error
    return parse_dispatches(value, where)


def _sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()
