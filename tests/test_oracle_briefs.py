"""`bench sets oracle-briefs`: each item's recorded oracle brief, read from synthetic stores in an OpenCode 2 host
store's shape, written beside the set and never into it, and the stores left as they were.

The scene: item widgets-1 has two quests. The older store holds the first, whose calls start an explorer and then,
late, the oracle. The newer store holds both, and the second quest started the oracle earlier, in a call that errored
once its session had started. Item widgets-2's quest starts an explorer, and calls the oracle once in a call the host
refused before it ran.
"""

import contextlib
import hashlib
import json
import logging
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from replay_bench import cli

from support import Kit, bench, edit_json, snapshot

SESSION_V2 = """CREATE TABLE `session_v2` (
  `id` text PRIMARY KEY, `project_id` text NOT NULL, `parent_id` text, `slug` text NOT NULL,
  `directory` text NOT NULL, `version` text NOT NULL, `agent` text, `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL
)"""
SESSION_MESSAGE = """CREATE TABLE `session_message` (
  `id` text PRIMARY KEY, `session_id` text NOT NULL, `type` text NOT NULL, `seq` integer NOT NULL,
  `time_created` integer NOT NULL, `time_updated` integer NOT NULL, `data` text NOT NULL
)"""

EARLY = "Judge step 2 against these criteria:\n1. Ünïcode stays as written.\n"
LATE = "Judge step 2 again, after the fixes.\n"
EXPLORE = "Find where the parser reads its last line.\n"
PREAMBLE = "You were dispatched by a parent session.\n\n"
"""What the host puts before a brief in the started session's first message: the brief read there would carry it."""


@dataclass
class Session:
    id: str
    parent: str | None = None
    agent: str = "orchestrator"
    messages: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    """Each message's type and data."""


def call(agent: str, prompt: str, at_ms: int, session: str | None, *, errored: bool = False) -> dict[str, Any]:
    """A `subagent` tool part, as the host records one. A call it refused before it ran has no session; one that errored
    after its session started keeps it."""
    sent = {"agent": agent, "description": "A step.", "prompt": prompt}
    state: dict[str, Any] = {"status": "error", "input": sent, "error": "The agent cannot be called here."}
    if session is not None and errored:
        state = {
            "status": "error",
            "input": sent,
            "error": "Aborted.",
            "metadata": {"sessionID": session, "status": "error"},
        }
    elif session is not None:
        state = {
            "status": "completed",
            "input": sent,
            "content": [{"type": "text", "text": "Done."}],
            "metadata": {"sessionID": session, "status": "completed", "truncated": False},
        }
    time = {"created": at_ms, "ran": at_ms + 1, "completed": at_ms + 2}
    return {"type": "tool", "id": f"call_{at_ms}", "name": "subagent", "executed": True, "state": state, "time": time}


def assistant(*parts: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    shell = {"type": "tool", "id": "call_sh", "name": "shell", "state": {"status": "completed", "input": {}}}
    content = [{"type": "reasoning", "text": "Next step."}, shell, *parts]
    return "assistant", {"time": {"created": 1}, "agent": "orchestrator", "content": content, "finish": "tool-calls"}


def user(text: str) -> tuple[str, dict[str, Any]]:
    return "user", {"time": {"created": 1}, "text": text, "files": [], "agents": []}


def started(session: str, prompt: str, parent: str) -> Session:
    return Session(session, parent=parent, agent="oracle", messages=[user(PREAMBLE + prompt)])


def write_store(path: Path, sessions: list[Session]) -> Path:
    """A store in WAL mode, closed as a `.backup` leaves one: with no `-wal` beside it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute(SESSION_V2)
        db.execute(SESSION_MESSAGE)
        for session in sessions:
            db.execute(
                "INSERT INTO session_v2 VALUES (?, 'proj', ?, 'slug', '/work', '2.4.2', ?, 1, 1)",
                (session.id, session.parent, session.agent),
            )
            db.executemany(
                "INSERT INTO session_message VALUES (?, ?, ?, ?, 1, 1, ?)",
                [
                    (f"msg_{session.id}_{seq}", session.id, kind, seq, json.dumps(data))
                    for seq, (kind, data) in enumerate(session.messages)
                ],
            )
        db.commit()
    return path


def first_quest(late: str = LATE) -> list[Session]:
    explore = call("explore", EXPLORE, 100, "ses_explore")
    return [
        Session(
            "ses_q1a",
            messages=[user("Fix the parser."), assistant(explore), assistant(call("oracle", late, 300, "ses_late"))],
        ),
        Session("ses_explore", parent="ses_q1a", agent="explore", messages=[user(PREAMBLE + EXPLORE)]),
        started("ses_late", late, "ses_q1a"),
    ]


def second_quest(early: str = EARLY) -> list[Session]:
    return [
        Session(
            "ses_q1b",
            messages=[user("Finish the parser."), assistant(call("oracle", early, 200, "ses_early", errored=True))],
        ),
        started("ses_early", early, "ses_q1b"),
    ]


def other_item() -> list[Session]:
    refused = call("oracle", "Judge it.\n", 150, None)
    return [
        Session("ses_q2", messages=[user("Add a flag."), assistant(call("explore", EXPLORE, 140, "ses_x"), refused)])
    ]


@dataclass(frozen=True, slots=True)
class Scene:
    data: Path
    live: Path
    older: Path
    newer: Path

    def stores(self, *paths: Path) -> list[str]:
        return ["--store", *(str(path) for path in paths or (self.older, self.newer))]

    def briefs(self) -> Path:
        return self.data / "briefs" / "oracle" / "first"


@pytest.fixture
def scene(tmp_path: Path, kit: Kit, monkeypatch: pytest.MonkeyPatch) -> Scene:
    """Set `first`, imported from a kit, two dated stores, and a config that names a live store apart from both."""
    data = tmp_path / "data"
    live = tmp_path / "live" / "opencode.db"
    config = tmp_path / "xdg" / "omh-replay-bench" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text(f"[roots]\ndata = {json.dumps(str(data))}\n[host]\nstore = {json.dumps(str(live))}\n")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    for key, quests in (("widgets-1", ["ses_q1a", "ses_q1b"]), ("widgets-2", ["ses_q2"])):
        kit.item(key, [kit.defect("D1")])
        edit_json(
            kit.path / "items" / key / "item.json",
            lambda item, quests=quests: item.update(
                quests=[{"id": quest, "ask": "", "done_claim": ""} for quest in quests]
            ),
        )
    assert bench("sets", "import", "verifier-replay", kit.path, "first") == cli.Exit.OK
    older = write_store(tmp_path / "corpora" / "2026-01-01" / "opencode.db", first_quest() + other_item())
    newer = write_store(
        tmp_path / "corpora" / "2026-01-08" / "opencode.db", first_quest() + second_quest() + other_item()
    )
    write_store(live, first_quest() + second_quest() + other_item())
    return Scene(data=data, live=live, older=older, newer=newer)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_brief_is_the_earliest_oracle_calls_prompt_under_any_of_the_items_quests(scene: Scene) -> None:
    assert bench("sets", "oracle-briefs", "first", *scene.stores()) == cli.Exit.OK

    assert (scene.briefs() / "widgets-1.md").read_bytes() == EARLY.encode()


def test_the_record_names_where_each_brief_came_from_and_the_items_with_none(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench("sets", "oracle-briefs", "first", *scene.stores()) == cli.Exit.OK

    assert sorted(path.name for path in scene.briefs().iterdir()) == ["briefs.json", "widgets-1.md"]
    assert json.loads((scene.briefs() / "briefs.json").read_text(encoding="utf-8")) == {
        "schema_version": 1,
        "searched": [sha256(scene.older), sha256(scene.newer)],
        "briefs": [
            {
                "key": "widgets-1",
                "quest": "ses_q1b",
                "dispatch": "ses_early",
                "called_ms": 200,
                "store_sha256": sha256(scene.newer),
            }
        ],
        "no_dispatch": ["widgets-2"],
    }
    assert "created oracle briefs of set first: 1 briefs, 1 items with none" in capsys.readouterr().out


def test_the_set_and_the_stores_are_left_as_they_were(scene: Scene) -> None:
    before = snapshot(scene.data / "sets"), snapshot(scene.older.parent.parent)

    assert bench("sets", "oracle-briefs", "first", *scene.stores()) == cli.Exit.OK

    assert (snapshot(scene.data / "sets"), snapshot(scene.older.parent.parent)) == before


def test_importing_the_same_briefs_again_writes_nothing(scene: Scene, capsys: pytest.CaptureFixture[str]) -> None:
    assert bench("sets", "oracle-briefs", "first", *scene.stores()) == cli.Exit.OK
    before = snapshot(scene.data)

    assert bench("sets", "oracle-briefs", "first", *scene.stores()) == cli.Exit.OK

    assert snapshot(scene.data) == before
    assert "unchanged oracle briefs of set first" in capsys.readouterr().out


@pytest.mark.parametrize(
    "sessions",
    [
        first_quest() + second_quest("Judge it.\n") + other_item(),
        # a snapshot of both quests from before either called the oracle
        [Session("ses_q1a"), Session("ses_q1b"), *other_item()],
    ],
    ids=["changed", "lost"],
)
def test_a_changed_or_lost_brief_is_refused_and_nothing_is_written(
    scene: Scene, sessions: list[Session], caplog: pytest.LogCaptureFixture
) -> None:
    assert bench("sets", "oracle-briefs", "first", *scene.stores()) == cli.Exit.OK
    before = snapshot(scene.data)
    changed = write_store(scene.newer.with_name("changed.db"), sessions)

    with caplog.at_level(logging.ERROR):
        assert bench("sets", "oracle-briefs", "first", *scene.stores(changed)) == cli.Exit.REFUSED

    assert snapshot(scene.data) == before
    assert "holds other briefs than the stores give now, for widgets-1" in caplog.text


def test_two_stores_with_different_briefs_for_one_dispatch_fail_naming_it_and_write_nothing(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    other = write_store(scene.older.with_name("other.db"), first_quest() + second_quest("Judge it.\n") + other_item())

    assert bench("sets", "oracle-briefs", "first", *scene.stores(scene.newer, other)) == cli.Exit.FOUND

    assert "first: widgets-1: dispatch-differs: dispatch ses_early:" in capsys.readouterr().out
    assert not (scene.data / "briefs").exists()


def test_a_quest_no_store_holds_fails_naming_it_and_writes_nothing(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench("sets", "oracle-briefs", "first", *scene.stores(scene.older)) == cli.Exit.FOUND

    assert "first: widgets-1: quest-missing: no store holds quest ses_q1b" in capsys.readouterr().out
    assert not (scene.data / "briefs").exists()


def test_a_store_whose_write_ahead_log_holds_writes_is_refused(scene: Scene) -> None:
    with contextlib.closing(sqlite3.connect(scene.newer)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("UPDATE session_v2 SET time_updated = 2")
        writer.commit()

        assert bench("sets", "oracle-briefs", "first", *scene.stores()) == cli.Exit.REFUSED

    assert not (scene.data / "briefs").exists()


def test_an_empty_write_ahead_log_beside_a_store_is_read_past(scene: Scene) -> None:
    for suffix in ("-wal", "-shm"):  # what an earlier open that was not immutable left beside a snapshot
        Path(f"{scene.newer}{suffix}").touch()

    assert bench("sets", "oracle-briefs", "first", *scene.stores()) == cli.Exit.OK

    assert (scene.briefs() / "widgets-1.md").read_bytes() == EARLY.encode()


def test_the_live_store_is_refused_by_any_path_to_it(scene: Scene, tmp_path: Path) -> None:
    alias = tmp_path / "alias"
    alias.symlink_to(scene.live.parent)
    stores = scene.stores(scene.older, alias / scene.live.name)

    assert bench("sets", "oracle-briefs", "first", *stores) == cli.Exit.REFUSED

    assert not (scene.data / "briefs").exists()


def test_a_set_that_is_not_there_is_a_usage_error(scene: Scene) -> None:
    assert bench("sets", "oracle-briefs", "third", *scene.stores()) == cli.Exit.USAGE
