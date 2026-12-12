"""`adapters.credential`: what `bench host` cannot show from outside: a row never names its key when printed, and a
host store whose table differs from the live one takes no row."""

import contextlib
import sqlite3
from pathlib import Path

import pytest

from replay_bench.adapters import credential

from support import PLANTED_KEY, PROVIDER, write_live_store


def test_a_row_printed_or_logged_names_its_id_and_never_its_key(tmp_path: Path) -> None:
    write_live_store(tmp_path / "live.db")

    row = credential.find(tmp_path / "live.db", PROVIDER)

    assert (row.id, row.key) == ("cred_taken", PLANTED_KEY)
    assert PLANTED_KEY not in f"{row!r} {row!s}"


def test_a_host_store_whose_table_has_other_columns_takes_no_row(tmp_path: Path) -> None:
    write_live_store(tmp_path / "live.db")
    host_store = tmp_path / "host.db"
    with contextlib.closing(sqlite3.connect(host_store)) as connection:
        connection.execute("CREATE TABLE credential (id text PRIMARY KEY, value text NOT NULL)")

    with pytest.raises(credential.CredentialError, match="store credentials differently"):
        credential.copy(credential.find(tmp_path / "live.db", PROVIDER), host_store)
    with contextlib.closing(sqlite3.connect(host_store)) as connection:
        assert connection.execute("SELECT count(*) FROM credential").fetchone() == (0,)


def test_a_key_still_in_the_write_ahead_log_is_found_there(tmp_path: Path) -> None:
    store = tmp_path / "host.db"
    write_live_store(store)
    with contextlib.closing(sqlite3.connect(store)) as held:  # open and never checkpointing: the write stays in the log
        held.execute("PRAGMA wal_autocheckpoint=0")
        held.execute(
            "UPDATE credential SET value = ? WHERE id = 'cred_other'", ('{"type": "key", "key": "sk-in-wal-0123"}',)
        )
        held.commit()

        assert credential.leftovers(store, ["sk-in-wal-0123"]) == ["host.db-wal"]
