"""The one credential row a scratch host takes from the live OpenCode store, its removal from the host's store, and the
setup token a host on a Claude subscription signs in with.

An OpenCode host reads its provider keys from its store's `credential` table, not from `auth.json`. A host takes
exactly one row: its provider's one active API-key row, or, for a provider that another program signs in to, its one
active `external` row, which says only that and holds no secret. Never an OAuth row, which the host would rotate on
refresh, writing a new token the live store never sees.

The live store is only ever read. With no `-wal` beside it the live service is stopped and its store is whole, so it
is opened `immutable`, which creates nothing: a read-only open of a WAL store with no `-wal` leaves an empty `-wal` and
`-shm` behind it. With a `-wal` there, it is read beside the running service as any reader does.

A deleted row stays in the database file's bytes until `VACUUM` rewrites the file, so removal is a delete, a vacuum
and a checkpoint, and then a byte search of every file of the host's home for what it signed in with: a role that
printed a key left it in its session, in the host's copy of that shell's output and in Claude Code's transcript.
"""

import contextlib
import json
import sqlite3
import stat
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

type Kind = Literal["key", "external"]
"""The kinds of row a host takes: one that holds an API key, or one that says another program holds the sign-in."""

TABLE = "credential"


class CredentialError(Exception):
    """A credential that cannot be taken: no store, no such row, more than one, a host store that cannot hold it, or a
    setup token's file that is not fit to read one from."""


@dataclass(frozen=True, slots=True, repr=False)
class Row:
    """One credential row, column by column, and what its value says: its kind, None for one no host takes, and the API
    key it holds, empty for any kind but `key`."""

    columns: tuple[str, ...]
    values: tuple[object, ...]
    id: str
    kind: Kind | None
    key: str

    def __repr__(self) -> str:
        return f"Row(id={self.id!r})"  # never the key, should a row reach a log or a traceback


def find(live_store: Path, integration: str, kind: Kind) -> Row:
    """The one active `kind` row of provider `integration` in the live store, read without writing to it.

    Raises:
        CredentialError: the store is missing or unreadable, or holds no such row, or more than one.
    """
    if not live_store.is_file():
        raise CredentialError(f"no live OpenCode store at {live_store}")
    columns, values = _read(live_store, f"SELECT * FROM {TABLE} WHERE integration_id = ? AND active = 1", integration)
    rows = [_row(columns, row) for row in values]
    found = [row for row in rows if row.kind == kind]
    if len(found) != 1:
        others = len(rows) - len(found)
        detail = f" (beside {others} active row{'s' * (others != 1)} of another kind)" if others else ""
        shown = "API-key" if kind == "key" else kind
        raise CredentialError(
            f"{live_store}: {len(found)} active {shown} rows for {integration}{detail}; a host takes exactly one"
        )
    return found[0]


def read_token(path: Path) -> str:
    """The setup token the file at `path` holds, which its owner alone may read.

    Raises:
        CredentialError: the file cannot be read, another user could read it, or it does not hold one token.
    """
    try:
        mode, text = path.stat().st_mode, path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise CredentialError(f"{path}: cannot read the setup token: {error}") from error
    if stat.S_IMODE(mode) & 0o077:
        raise CredentialError(f"{path}: other users can read the setup token: chmod 600 it")
    words = text.split()
    if len(words) != 1:
        raise CredentialError(
            f"{path}: holds {len(words)} words, not one setup token: a terminal may have wrapped it as you copied it"
        )
    return words[0]


def key_of(store: Path, row_id: str) -> str:
    """The API key row `row_id` of `store` holds, read without writing to it: in the live store, what `leftovers`
    searches a host store for once that store's own rows are gone; in a host's, what no run's events may hold. Empty
    when the row is gone.

    Raises:
        CredentialError: the store is missing or unreadable.
    """
    if not store.is_file():
        raise CredentialError(f"no OpenCode store at {store}")
    columns, values = _read(store, f"SELECT * FROM {TABLE} WHERE id = ?", row_id)
    return next((key for row in values if (key := _row(columns, row).key)), "")


def copy(row: Row, host_store: Path) -> None:
    """Insert `row` into the host's store, whose `credential` table must have the live table's columns, in order.

    Raises:
        CredentialError: the host store is missing, or its table differs from the live one.
    """
    if not host_store.is_file():
        raise CredentialError(f"no host store at {host_store}: the host never started")
    try:
        with _connect(str(host_store)) as connection:
            columns = tuple(column[1] for column in connection.execute(f"PRAGMA table_info({TABLE})"))
            if columns != row.columns:
                raise CredentialError(
                    f"{host_store}: its {TABLE} table has columns {', '.join(columns) or 'none'}, the live store's "
                    f"{', '.join(row.columns)}: the two OpenCode versions store credentials differently"
                )
            marks = ", ".join("?" * len(row.values))
            connection.execute(f"INSERT INTO {TABLE} VALUES ({marks})", row.values)
            connection.commit()
    except sqlite3.Error as error:
        raise CredentialError(f"{host_store}: cannot write the credential row: {error}") from error


def delete(host_store: Path) -> tuple[Row, ...]:
    """Delete every credential row of the host's store, and return them, for `leftovers` to search for their keys. A
    store that is missing, or that has no credential table, holds none: `copy` refuses such a store, so a host whose
    CLI keeps its credentials elsewhere can still go down.

    Raises:
        CredentialError: the store cannot be read or written.
    """
    if not host_store.is_file():
        return ()
    try:
        with _connect(str(host_store)) as connection:
            if not _has_table(connection):
                return ()
            cursor = connection.execute(f"SELECT * FROM {TABLE}")
            columns = tuple(column[0] for column in cursor.description)
            rows = tuple(_row(columns, row) for row in cursor.fetchall())
            connection.execute(f"DELETE FROM {TABLE}")
            connection.commit()
    except sqlite3.Error as error:
        raise CredentialError(f"{host_store}: cannot delete its credential rows: {error}") from error
    return rows


def vacuum(host_store: Path) -> None:
    """Rewrite the host's store without the pages deleted rows left, and empty its write-ahead log into it.

    Raises:
        CredentialError: the store cannot be rewritten, as when a server still holds it.
    """
    if not host_store.is_file():
        return
    try:
        with _connect(str(host_store)) as connection:
            connection.execute("VACUUM")
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error as error:
        raise CredentialError(f"{host_store}: cannot vacuum it: {error}") from error


def leftovers(root: Path, keys: Sequence[str]) -> list[str]:
    """The files below `root` that still hold any of `keys`, byte for byte, each by its path there. A link is not
    followed, since what it names is not the host's, and a file that cannot be read is counted: nothing shows it clean.
    """
    needles = [key.encode() for key in keys if key]

    def holds(path: Path) -> bool:
        try:
            content = path.read_bytes()
        except OSError:
            return True
        return any(needle in content for needle in needles)

    files = (path for path in sorted(root.rglob("*")) if path.is_file() and not path.is_symlink()) if needles else ()
    return [path.relative_to(root).as_posix() for path in files if holds(path)]


def count(host_store: Path) -> int | None:
    """How many credential rows the host's store holds, read without writing to it; None with no store.

    Raises:
        CredentialError: the store cannot be read.
    """
    if not host_store.is_file():
        return None
    return len(_read(host_store, f"SELECT id FROM {TABLE}")[1])


def _read(store: Path, query: str, *params: str) -> tuple[tuple[str, ...], list[tuple[object, ...]]]:
    """The columns and rows `query` selects from `store`, opened so that nothing is written beside it.

    Raises:
        CredentialError: the store cannot be read.
    """
    mode = "mode=ro" if Path(f"{store}-wal").exists() else "mode=ro&immutable=1"
    try:
        with _connect(f"file:{store}?{mode}", uri=True) as connection:
            cursor = connection.execute(query, params)
            return tuple(column[0] for column in cursor.description), [tuple(row) for row in cursor.fetchall()]
    except sqlite3.Error as error:
        raise CredentialError(f"{store}: cannot read its credentials: {error}") from error


def _has_table(connection: sqlite3.Connection) -> bool:
    query = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?"
    return connection.execute(query, (TABLE,)).fetchone() is not None


def _connect(database: str, *, uri: bool = False) -> contextlib.closing[sqlite3.Connection]:
    """A connection closed on leaving, which `sqlite3.Connection`'s own context manager does not do: it only commits."""
    return contextlib.closing(sqlite3.connect(database, uri=uri))


def _row(columns: tuple[str, ...], values: tuple[object, ...]) -> Row:
    fields = dict(zip(columns, values, strict=True))
    kind: Kind | None = None
    key = ""
    with contextlib.suppress(TypeError, json.JSONDecodeError):  # a value that is not JSON is no row a host takes
        match json.loads(str(fields.get("value", ""))):
            case {"type": "key", "key": str(held)} if held:
                kind, key = "key", held
            case {"type": "external"}:
                kind = "external"
    return Row(columns, values, str(fields.get("id", "")), kind, key)
