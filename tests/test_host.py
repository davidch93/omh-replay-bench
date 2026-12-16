"""`bench host`: a scratch host comes up holding exactly one credential row, serves what its arm asks for or says how
it differs, and goes down leaving no byte of what it signed in with in any file of its home. Run against the fake CLI
in `tests/fake_opencode.py`, on a machine of the test's own (`conftest.machine`)."""

import base64
import contextlib
import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

from replay_bench import cli, config
from replay_bench.adapters import credential, proc
from replay_bench.adapters import host as host_adapter

from support import (
    OPENCODE,
    OTHER_KEYS,
    PIN,
    PLANTED_KEY,
    PLANTED_TOKEN,
    Machine,
    bench,
    holding_the_token,
    install_claude,
    snapshot,
    store_files,
    write_json,
)

GONE_WITHIN_S = 10.0


@pytest.fixture
def hosts(machine: Machine) -> Iterator[Machine]:
    """`machine`, with every server a host of the test runs stopped at its end, recorded or not, under whichever hosts
    root the test used: no fake server outlives a failing test."""
    yield machine
    for pid, _ in servers(machine.root):
        proc.stop(pid, grace_s=GONE_WITHIN_S)


def servers(under: Path) -> list[tuple[int, str]]:
    """Every process running as a server the CLI of a host home below `under`, with its command line."""
    listed = subprocess.run(["ps", "-ax", "-ww", "-o", "pid=,command="], capture_output=True, text=True, check=True)
    running = [line.strip().split(" ", 1) for line in listed.stdout.splitlines()]
    return [
        (int(pid), command)
        for pid, command in running
        if f"{under}/" in command and "/bin/opencode-host serve" in command
    ]


def host_store(machine: Machine, name: str = "example") -> Path:
    return machine.home(name) / "data" / "opencode" / "opencode.db"


def holding_the_key(store: Path, key: str = PLANTED_KEY) -> list[str]:
    return [name for name, content in store_files(store).items() if key.encode() in content]


def listed_models(machine: Machine, name: str = "example") -> list[str]:
    """The models the host's server lists now, asked once."""
    home = machine.home(name)
    url = json.loads((home / "host.json").read_text(encoding="utf-8"))["server"]["url"]
    sign_in = base64.b64encode(f"opencode:{(home / 'password').read_text(encoding='utf-8').strip()}".encode()).decode()
    headers = {"Authorization": f"Basic {sign_in}", "x-opencode-directory": str(home / "work")}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(urllib.request.Request(f"{url}/api/model", headers=headers), timeout=10) as answer:
        return [f"{model['providerID']}/{model['id']}" for model in json.load(answer)["data"]]


def none_arm(machine: Machine) -> Path:
    """The machine's arm on no OMH, named `none-model-large`."""
    text = machine.arm.read_text(encoding="utf-8")
    omh = text[text.index("[omh]") : text.index("[model]")]
    path = machine.root / "none-model-large.toml"
    path.write_text(text.replace(omh, "").replace('name = "example"', 'name = "none-model-large"'), encoding="utf-8")
    return path


def test_up_check_down_runs_clean_and_leaves_no_byte_of_the_key(hosts: Machine) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    assert holding_the_key(host_store(hosts)) == ["opencode.db"]
    assert (hosts.home() / "password").stat().st_mode & 0o777 == 0o600
    assert bench("host", "check", "example") == cli.Exit.OK
    assert bench("host", "down", "example") == cli.Exit.OK

    assert store_files(host_store(hosts))  # the store is still there, for its sessions
    assert holding_the_key(host_store(hosts)) == []
    assert not (hosts.home() / "password").exists()


@pytest.mark.parametrize("omh", [True, False], ids=["omh-commit", "no-omh"])
def test_a_host_on_claude_signs_in_with_the_setup_token_and_goes_down_leaving_no_byte_of_it(
    hosts: Machine, omh: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    hosts.on_claude()
    arm = hosts.arm if omh else none_arm(hosts)
    name = "example" if omh else "none-model-large"
    home = hosts.home(name)
    assert bench("host", "up", arm) == cli.Exit.OK
    capsys.readouterr()
    assert bench("host", "check", name) == cli.Exit.OK
    assert f"  OpenCode {OPENCODE}, Claude Code 2.1.326\n" in capsys.readouterr().out

    seen = json.loads((home / "state" / "fake-env.json").read_text(encoding="utf-8"))
    assert seen["CLAUDE_CODE_OAUTH_TOKEN"] == hashlib.sha256(PLANTED_TOKEN.encode()).hexdigest()
    assert holding_the_token(home) == ["claude-token"]  # so neither its record, its config nor its log holds it
    assert (home / "claude-token").stat().st_mode & 0o777 == 0o600
    with contextlib.closing(sqlite3.connect(host_store(hosts, name))) as connection:
        assert connection.execute("SELECT id FROM credential").fetchall() == [("cred_claude",)]
    capsys.readouterr()

    assert bench("host", "down", name) == cli.Exit.OK
    assert "1 credential row deleted" in capsys.readouterr().out
    assert holding_the_token(home) == []


def test_a_host_on_claude_stays_on_the_version_it_came_up_with_when_an_update_repoints_claude(
    hosts: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    hosts.on_claude()
    came_up_with, updated = hosts.root / "claude-old", hosts.root / "claude-new"
    for version in (came_up_with, updated):
        install_claude(version)
    write_json(updated / "fake-claude.json", {"version": "2.1.999"})
    on_path = hosts.bun / "claude"
    on_path.unlink()
    on_path.symlink_to(came_up_with / "claude")
    assert bench("host", "up", hosts.arm) == cli.Exit.OK

    on_path.unlink()
    on_path.symlink_to(updated / "claude")
    capsys.readouterr()
    assert bench("host", "check", "example") == cli.Exit.OK
    assert "Claude Code 2.1.326\n" in capsys.readouterr().out


def test_a_failed_up_on_claude_leaves_no_token(hosts: Machine) -> None:
    hosts.on_claude()
    hosts.fake(fail_boot=2)  # the second boot, after the token went in

    assert bench("host", "up", hosts.arm) == cli.Exit.REFUSED
    assert holding_the_token(hosts.home()) == []


@pytest.mark.parametrize(
    ("broken", "reason"),
    [
        ("missing", "cannot read the setup token"),
        ("shared", "other users can read the setup token: chmod 600 it"),
        ("wrapped", "holds 2 words, not one setup token"),
        ("no-claude", "claude is not on your PATH"),
        ("no-row", "0 active external rows for claude-agent"),
    ],
)
def test_up_refuses_a_claude_sign_in_it_cannot_make_before_building_anything(
    hosts: Machine, broken: str, reason: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    hosts.on_claude()
    match broken:
        case "missing":
            hosts.token.unlink()
        case "shared":
            hosts.token.chmod(0o640)
        case "wrapped":
            hosts.token.write_text(f"{PLANTED_TOKEN[:20]}\n{PLANTED_TOKEN[20:]}\n", encoding="utf-8")
        case "no-claude":
            (hosts.bun / "claude").unlink()
            monkeypatch.setenv("PATH", f"{hosts.bun}:/usr/bin:/bin")
        case "no-row":
            with contextlib.closing(sqlite3.connect(hosts.live_store)) as connection:
                connection.execute("DELETE FROM credential WHERE id = 'cred_claude'")
                connection.commit()

    assert bench("host", "up", hosts.arm) == cli.Exit.REFUSED
    assert reason in caplog.text
    assert PLANTED_TOKEN[20:] not in caplog.text
    assert not hosts.home().exists()


def test_up_on_claude_with_no_setup_token_configured_says_how_to_make_one(
    hosts: Machine, caplog: pytest.LogCaptureFixture
) -> None:
    hosts.on_claude()
    hosts.config()

    assert bench("host", "up", hosts.arm) == cli.Exit.USAGE
    assert "save what `claude setup-token` prints" in caplog.text
    assert not hosts.home().exists()


def test_down_names_each_file_a_role_left_the_token_in_and_purge_removes_them(
    hosts: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    hosts.on_claude()
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    # The server's shells inherit the token, so a role that prints its environment leaves it in both of these.
    for left in ("data/opencode/shell/1/sh_1.out", ".claude/projects/widgets/session.jsonl"):
        (hosts.home() / left).parent.mkdir(parents=True)
        (hosts.home() / left).write_text(f"CLAUDE_CODE_OAUTH_TOKEN={PLANTED_TOKEN}\n", encoding="utf-8")
    both = ".claude/projects/widgets/session.jsonl, data/opencode/shell/1/sh_1.out"

    for _ in range(2):  # the second still knows what to search for
        capsys.readouterr()
        assert bench("host", "down", "example") == cli.Exit.FOUND
        assert f"the credential key is still in {both}" in capsys.readouterr().out
    assert bench("host", "down", "example", "--purge") == cli.Exit.FOUND
    assert not hosts.home().exists()


def test_up_leaves_one_server_running_and_down_none(hosts: Machine) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    assert len(servers(hosts.home())) == 1  # the boot that made the store was stopped before the row went in

    assert bench("host", "down", "example") == cli.Exit.OK
    assert servers(hosts.home()) == []


def test_up_refuses_a_host_whose_path_reaches_a_forge_cli(
    hosts: Machine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    system = hosts.root / "system-bin"
    system.mkdir()
    (system / "gh").write_text("#!/bin/sh\n", encoding="utf-8")
    (system / "gh").chmod(0o755)
    monkeypatch.setattr(host_adapter, "SYSTEM_PATH", (str(system), *host_adapter.SYSTEM_PATH))

    assert bench("host", "up", hosts.arm) == cli.Exit.REFUSED
    assert f"reaches gh at {system / 'gh'}" in caplog.text
    assert holding_the_key(host_store(hosts)) == []


def test_down_whose_vacuum_is_skipped_fails_naming_the_file_that_holds_the_key(
    hosts: Machine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    monkeypatch.setattr(credential, "vacuum", lambda _store: None)

    assert bench("host", "down", "example") == cli.Exit.FOUND
    assert holding_the_key(host_store(hosts)) == ["opencode.db"]
    assert "the credential key is still in data/opencode/opencode.db" in capsys.readouterr().out


def test_a_later_down_still_searches_for_the_key_once_the_rows_are_gone(
    hosts: Machine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    vacuum = credential.vacuum
    monkeypatch.setattr(credential, "vacuum", lambda _store: None)
    assert bench("host", "down", "example") == cli.Exit.FOUND

    # The first down deleted the row: only the live store's copy of the key can show the second one what to look for.
    assert bench("host", "down", "example") == cli.Exit.FOUND
    capsys.readouterr()
    monkeypatch.setattr(credential, "vacuum", vacuum)
    assert bench("host", "down", "example") == cli.Exit.OK
    assert holding_the_key(host_store(hosts)) == []
    assert "0 credential rows deleted" in capsys.readouterr().out


def test_up_takes_only_the_pinned_providers_one_active_api_key_row(hosts: Machine) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK

    with contextlib.closing(sqlite3.connect(host_store(hosts))) as connection:
        assert connection.execute("SELECT id FROM credential").fetchall() == [("cred_taken",)]
    assert [key for key in OTHER_KEYS if holding_the_key(host_store(hosts), key)] == []


@pytest.mark.parametrize("held", [False, True], ids=["service-stopped", "service-running"])
def test_up_leaves_the_live_store_as_it_was(hosts: Machine, held: bool) -> None:
    with contextlib.ExitStack() as stack:
        if held:  # the live service holds its store open, so its -wal and -shm are there
            writer = stack.enter_context(contextlib.closing(sqlite3.connect(hosts.live_store)))
            writer.execute("UPDATE credential SET time_updated = 2 WHERE id = 'cred_other'")
            writer.commit()
        before = snapshot(hosts.live_store.parent)

        assert bench("host", "up", hosts.arm) == cli.Exit.OK

        after = snapshot(hosts.live_store.parent)
        assert after.keys() == before.keys()
        assert {name: after[name] for name in after if not name.endswith("-shm")} == {
            name: before[name] for name in before if not name.endswith("-shm")
        }


@pytest.mark.parametrize(
    ("rows", "reason"),
    [
        ("INSERT INTO credential VALUES ('cred_second', 'example-gateway', 'x', ?, NULL, NULL, 1, 1, 1)", "2 active"),
        ("UPDATE credential SET active = 0 WHERE id = 'cred_taken' AND ? IS NOT NULL", "0 active"),
    ],
    ids=["two-rows", "no-row"],
)
def test_up_refuses_a_provider_without_exactly_one_active_api_key_row(
    hosts: Machine, rows: str, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    with contextlib.closing(sqlite3.connect(hosts.live_store)) as connection:
        connection.execute(rows, (json.dumps({"type": "key", "key": "sk-second-0123456789abcdef"}),))
        connection.commit()

    assert bench("host", "up", hosts.arm) == cli.Exit.REFUSED
    assert reason in caplog.text
    assert not hosts.home().exists()


@pytest.mark.parametrize("inside", ["data root", "corpora directory"])
def test_up_refuses_a_hosts_root_where_every_path_would_trip_the_leak_audit(
    hosts: Machine, inside: str, caplog: pytest.LogCaptureFixture
) -> None:
    root = hosts.root / "data" / "hosts" if inside == "data root" else hosts.root / config.CORPORA / "hosts"
    hosts.config(hosts_root=str(root))

    assert bench("host", "up", hosts.arm) == cli.Exit.REFUSED
    assert f"is inside the {inside}" in caplog.text or f"names the {inside}" in caplog.text
    assert not root.exists()


def test_up_refuses_a_name_another_host_has_and_leaves_that_host_up(
    hosts: Machine, caplog: pytest.LogCaptureFixture
) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK

    assert bench("host", "up", hosts.arm) == cli.Exit.REFUSED
    assert "--purge, or --name another" in caplog.text
    assert "kept for its log" not in caplog.text
    assert bench("host", "check", "example") == cli.Exit.OK


def test_a_failed_up_leaves_no_server_running_and_no_key_in_the_store(
    hosts: Machine, caplog: pytest.LogCaptureFixture
) -> None:
    hosts.fake(fail_boot=2)  # the second boot, after the row went in

    assert bench("host", "up", hosts.arm) == cli.Exit.REFUSED
    assert "exited before it listened" in caplog.text
    assert holding_the_key(host_store(hosts)) == []
    record = json.loads((hosts.home() / "host.json").read_text(encoding="utf-8"))
    assert ("server" in record, "credential" in record) == (False, False)


def test_the_hosts_server_runs_on_its_own_homes_with_none_of_the_maintainers_variables(
    hosts: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BENCH_PLANTED_SECRET", "x")
    assert bench("host", "up", hosts.arm) == cli.Exit.OK

    home = hosts.home()
    seen = json.loads((home / "state" / "fake-env.json").read_text(encoding="utf-8"))
    assert "BENCH_PLANTED_SECRET" not in seen
    assert (seen["HOME"], seen["XDG_DATA_HOME"], seen["CLAUDE_CODE_TMPDIR"], seen["PATH"]) == (
        str(home),
        str(home / "data"),
        str(home / "tmp"),
        f"{home / 'bin'}:/usr/bin:/bin",
    )
    assert seen["BENCH_SHARED_CACHE"] == str(hosts.root / "shared-cache")
    assert sorted(entry.name for entry in (home / "bin").iterdir()) == ["git", "opencode-host"]


def test_the_hosts_config_is_the_base_then_omhs_entry_then_the_pin(hosts: Machine) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK

    written = json.loads((hosts.home() / "config" / "opencode" / "opencode.jsonc").read_text(encoding="utf-8"))
    assert written == {
        "$schema": "https://opencode.ai/config.json",
        "providers": {"example-gateway": {"name": "Example"}},
        "model": "example-gateway/model-small",
        "plugins": [
            {
                "package": f"file://{hosts.hosts / '.omh' / hosts.omh.commits[0] / 'packages' / 'opencode2'}",
                "options": {"budgets": {"ceilingUSD": 20}},
            }
        ],
        "agents": {"reviewer": {"model": "example-gateway/model-large#high"}},
    }


def test_up_stages_the_arms_commit_once_from_the_omh_clone_with_its_locked_dependencies(
    hosts: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BENCH_PLANTED_SECRET", "x")
    first = hosts.omh.commits[0]
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    assert bench("host", "up", hosts.arm, "--name", "second") == cli.Exit.OK

    trees = hosts.hosts / ".omh"
    assert [path.name for path in trees.iterdir()] == [first]
    tree = trees / first
    assert (tree / "packages" / "opencode2" / "src" / "index.ts").read_text() == 'export const AT = "first";\n'
    assert not (tree / "scratch.txt").exists()
    assert not (tree / ".git").exists()
    assert (tree / "node_modules" / ".fake-bun").is_file()
    [call] = hosts.bun_calls()
    staging = Path(call["cwd"])
    assert (call["argv"], staging.parent, staging.name.startswith(f".{first}.")) == (
        ["install", "--frozen-lockfile", "--ignore-scripts"],
        trees,
        True,
    )
    assert (call["env"]["HOME"], call["env"]["BUN_INSTALL_CACHE_DIR"]) == (str(staging), str(trees / ".bun"))
    assert "BENCH_PLANTED_SECRET" not in call["env"]
    record = json.loads((hosts.home() / "host.json").read_text(encoding="utf-8"))
    assert record["omh"] == {"commit": first}
    config = hosts.home() / "config" / "opencode" / "opencode.jsonc"
    assert config.read_bytes() == (hosts.home("second") / "config" / "opencode" / "opencode.jsonc").read_bytes()


def test_check_names_the_commit_its_host_serves_and_fails_once_the_arm_names_another(
    hosts: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    first, second = hosts.omh.commits
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    capsys.readouterr()
    assert bench("host", "check", "example") == cli.Exit.OK
    assert f"  OMH commit {first}\n" in capsys.readouterr().out

    hosts.arm.write_text(hosts.arm.read_text(encoding="utf-8").replace(first, second), encoding="utf-8")

    assert bench("host", "check", "example") == cli.Exit.FOUND
    out = capsys.readouterr().out
    assert f"  OMH commit {first}\n" in out
    assert f"host example: omh-differs: serves commit {first[:12]}, arm commit {second[:12]}" in out


def test_an_arm_on_no_omh_loads_no_plugin_and_its_check_passes(
    hosts: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench("host", "up", none_arm(hosts)) == cli.Exit.OK
    home = hosts.home("none-model-large")

    written = json.loads((home / "config" / "opencode" / "opencode.jsonc").read_text(encoding="utf-8"))
    assert "plugins" not in written
    assert not (hosts.hosts / ".omh").exists()
    assert hosts.bun_calls() == []
    assert json.loads((home / "host.json").read_text(encoding="utf-8"))["omh"] is None
    capsys.readouterr()
    assert bench("host", "check", "none-model-large") == cli.Exit.OK
    assert "  no OMH\n" in capsys.readouterr().out

    hosts.fake(stray=True)
    assert bench("host", "check", "none-model-large") == cli.Exit.FOUND
    out = capsys.readouterr().out
    assert "host none-model-large: plugin-loaded: serves local /elsewhere/stray: the arm runs OpenCode alone" in out


def test_a_critics_host_stages_its_omh_commit_and_loads_no_plugin(
    hosts: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    hosts.on_critic()
    first, second = hosts.omh.commits
    assert bench("host", "up", hosts.arm) == cli.Exit.OK

    written = json.loads((hosts.home() / "config" / "opencode" / "opencode.jsonc").read_text(encoding="utf-8"))
    assert ("plugins" in written, list(written["agents"])) == (False, ["critic"])
    assert (hosts.hosts / ".omh" / first).is_dir()
    assert bench("host", "check", "example") == cli.Exit.OK

    hosts.arm.write_text(hosts.arm.read_text(encoding="utf-8").replace(first, second), encoding="utf-8")
    assert bench("host", "check", "example") == cli.Exit.FOUND
    assert f"host example: omh-differs: staged commit {first[:12]}, arm commit {second[:12]}" in capsys.readouterr().out


@pytest.mark.parametrize(("omh", "agent"), [(True, "conductor"), (False, "build")])
def test_a_quests_model_pin_is_on_the_agent_a_user_talks_to(hosts: Machine, omh: bool, agent: str) -> None:
    hosts.on_quest()
    if not omh:
        text = hosts.arm.read_text(encoding="utf-8")
        hosts.arm.write_text(text[: text.index("[omh]")] + text[text.index("[model]") :], encoding="utf-8")
    assert bench("host", "up", hosts.arm) == cli.Exit.OK

    written = json.loads((hosts.home() / "config" / "opencode" / "opencode.jsonc").read_text(encoding="utf-8"))
    assert ("plugins" in written, written["agents"]) == (omh, {agent: {"model": PIN}})
    assert bench("host", "check", "example") == cli.Exit.OK


def test_up_loads_the_tree_another_host_placed_while_it_staged_the_same_commit(hosts: Machine) -> None:
    trees = hosts.hosts / ".omh"
    write_json(hosts.bun / "fake-bun.json", {"raced": str(trees / hosts.omh.commits[0])})

    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    assert [path.name for path in trees.iterdir()] == [hosts.omh.commits[0]]
    assert bench("host", "check", "example") == cli.Exit.OK


def test_up_refuses_a_commit_the_omh_clone_does_not_hold_before_building_anything(
    hosts: Machine, caplog: pytest.LogCaptureFixture
) -> None:
    absent = "f" * 40
    first = hosts.omh.commits[0]
    hosts.arm.write_text(hosts.arm.read_text(encoding="utf-8").replace(first, absent), encoding="utf-8")

    assert bench("host", "up", hosts.arm) == cli.Exit.REFUSED
    assert f"the omh clone at {hosts.omh.path} holds no commit {absent}: fetch it there first" in caplog.text
    assert not hosts.home().exists()


def test_up_refuses_a_commit_arm_when_the_config_names_no_omh_clone(
    hosts: Machine, caplog: pytest.LogCaptureFixture
) -> None:
    hosts.config(omh_repo=None)

    assert bench("host", "up", hosts.arm) == cli.Exit.USAGE
    assert "name a local clone of omh, [host] omh_repo" in caplog.text
    assert not hosts.home().exists()


def test_up_refuses_when_no_bun_is_on_the_path(
    hosts: Machine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")

    assert bench("host", "up", hosts.arm) == cli.Exit.REFUSED
    assert "bun is not on your PATH" in caplog.text
    assert not hosts.home().exists()


def test_a_failed_bun_install_leaves_no_server_running_and_no_key_in_the_store(
    hosts: Machine, caplog: pytest.LogCaptureFixture
) -> None:
    hosts.fail_bun()

    assert bench("host", "up", hosts.arm) == cli.Exit.REFUSED
    assert "bun install in omh commit" in caplog.text
    assert "lockfile is frozen" in caplog.text
    assert list((hosts.hosts / ".omh").iterdir()) == []
    assert servers(hosts.root) == []
    assert holding_the_key(host_store(hosts)) == []


@pytest.mark.parametrize(
    ("planted", "rule"),
    [
        ({"model": "example-gateway/model-small"}, "model-differs"),
        ({"omh": "missing"}, "omh-missing"),
        ({"omh": "failed"}, "omh-failed"),
    ],
    ids=["model", "no-omh", "omh-failed"],
)
def test_check_fails_naming_how_the_host_differs_from_its_arm(
    hosts: Machine, planted: dict[str, str], rule: str, capsys: pytest.CaptureFixture[str]
) -> None:
    hosts.fake(**planted)
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    capsys.readouterr()

    assert bench("host", "check", "example") == cli.Exit.FOUND
    assert f": {rule}: " in capsys.readouterr().out


def test_check_against_another_arm_names_what_differs(hosts: Machine, capsys: pytest.CaptureFixture[str]) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    other = hosts.root / "other.toml"
    other.write_text(hosts.arm.read_text(encoding="utf-8").replace(OPENCODE, "2.5.2"), encoding="utf-8")
    capsys.readouterr()

    assert bench("host", "check", "example", "--arm", other) == cli.Exit.FOUND
    assert f"opencode-version: serves {OPENCODE}, arm 2.5.2" in capsys.readouterr().out


@pytest.mark.parametrize("edited", ["options", "overlay", "base"])
def test_check_fails_once_the_arm_or_the_base_would_build_another_config(
    hosts: Machine, edited: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    # None of these reaches what the host serves: only the config the host was built with shows them.
    arm = hosts.arm.read_text(encoding="utf-8")
    if edited == "options":
        hosts.arm.write_text(arm.replace("ceilingUSD = 20", "ceilingUSD = 5"), encoding="utf-8")
    elif edited == "overlay":
        hosts.arm.write_text(arm + '\n[host.overlay]\nshare = "disabled"\n', encoding="utf-8")
    else:
        base = json.loads((hosts.root / "base.json").read_text(encoding="utf-8"))
        write_json(hosts.root / "base.json", base | {"share": "disabled"})
    capsys.readouterr()

    assert bench("host", "check", "example") == cli.Exit.FOUND
    assert ": config-differs: " in capsys.readouterr().out


def test_check_against_an_arm_that_differs_only_in_its_name_and_limits_passes(hosts: Machine) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    pilot = hosts.root / "pilot.toml"
    arm = hosts.arm.read_text(encoding="utf-8")
    pilot.write_text(arm.replace('name = "example"', 'name = "pilot"').replace("budget_usd = 1", "budget_usd = 2"))

    assert bench("host", "check", "example", "--arm", pilot) == cli.Exit.OK


def test_up_waits_for_a_server_that_answers_before_it_lists_the_pinned_model(hosts: Machine) -> None:
    hosts.fake(lazy=4)
    assert bench("host", "up", hosts.arm) == cli.Exit.OK

    assert "example-gateway/model-large" in listed_models(hosts)


def test_up_refuses_a_pin_its_host_never_lists_naming_the_models_it_does(
    hosts: Machine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(host_adapter, "LOAD_TIMEOUT_S", 0.5)
    hosts.fake(unlisted=True)

    assert bench("host", "up", hosts.arm) == cli.Exit.REFUSED
    assert "does not list example-gateway/model-large, which the arm pins" in caplog.text
    assert "it lists example-gateway/model-small" in caplog.text
    assert servers(hosts.root) == []
    assert holding_the_key(host_store(hosts)) == []


def test_check_waits_for_a_host_that_loads_its_plugins_on_first_request(hosts: Machine) -> None:
    hosts.fake(lazy=4)
    assert bench("host", "up", hosts.arm) == cli.Exit.OK

    assert bench("host", "check", "example") == cli.Exit.OK


def test_check_prints_the_served_agents_model_and_its_system_prompts_hash(
    hosts: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    capsys.readouterr()

    assert bench("host", "check", "example") == cli.Exit.OK
    out = capsys.readouterr().out
    assert "agent reviewer: example-gateway/model-large#high, steps 50, system sha256 " in out
    tree = hosts.hosts / ".omh" / hosts.omh.commits[0]
    assert f"  plugin omh, local {tree / 'packages' / 'opencode2'}: active\n" in out


def test_a_bundle_host_serves_its_copy_and_check_fails_once_the_arms_bundle_changes(
    hosts: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    dist = hosts.root / "build" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.js").write_text("export default {};\n", encoding="utf-8")
    hosts.arm.write_text(
        hosts.arm.read_text(encoding="utf-8").replace(
            f'commit = "{hosts.omh.commits[0]}"', f"bundle = {json.dumps(str(dist))}"
        ),
        encoding="utf-8",
    )
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    assert bench("host", "check", "example") == cli.Exit.OK
    assert (hosts.home() / "omh" / "dist" / "index.js").is_file()

    (dist / "index.js").write_text("export default { rebuilt: true };\n", encoding="utf-8")
    capsys.readouterr()

    assert bench("host", "check", "example") == cli.Exit.FOUND
    assert "omh-differs: serves bundle " in capsys.readouterr().out


def test_check_on_a_host_that_is_down_fails(hosts: Machine) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    assert bench("host", "down", "example") == cli.Exit.OK

    assert bench("host", "check", "example") == cli.Exit.FOUND


def test_down_stops_the_whole_process_group_of_the_server(hosts: Machine) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    pid = json.loads((hosts.home() / "host.json").read_text(encoding="utf-8"))["server"]["pid"]

    assert bench("host", "down", "example") == cli.Exit.OK
    with pytest.raises(ProcessLookupError):
        os.killpg(pid, 0)


def test_down_refuses_to_stop_a_process_that_is_not_the_hosts_server(
    hosts: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    assert bench("host", "down", "example") == cli.Exit.OK
    stranger = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], start_new_session=True)
    try:
        record_file = hosts.home() / "host.json"
        record = json.loads(record_file.read_text(encoding="utf-8"))
        write_json(record_file, record | {"server": {"url": "http://127.0.0.1:9", "pid": stranger.pid}})

        assert bench("host", "down", "example", "--purge") == cli.Exit.REFUSED
        assert stranger.poll() is None
        assert hosts.home().is_dir()  # not purged: the refusal is the maintainer's to read
        assert "not this host's server: left running" in capsys.readouterr().out
    finally:
        stranger.kill()
        stranger.wait()


def test_down_purge_removes_the_home(hosts: Machine) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK

    assert bench("host", "down", "example", "--purge") == cli.Exit.OK
    assert not hosts.home().exists()


def test_down_purge_removes_a_home_whose_store_holds_the_key_outside_its_rows(
    hosts: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    # A copy no delete of credential rows reaches, so no later down without --purge could ever remove it.
    with contextlib.closing(sqlite3.connect(host_store(hosts))) as connection:
        connection.execute("CREATE TABLE copied (value text)")
        connection.execute("INSERT INTO copied VALUES (?)", (PLANTED_KEY,))
        connection.commit()
    capsys.readouterr()

    assert bench("host", "down", "example", "--purge") == cli.Exit.FOUND
    assert not hosts.home().exists()
    assert "the credential key was still in data/opencode/opencode.db: removed with the home" in capsys.readouterr().out


def test_down_refuses_a_name_that_reaches_outside_the_hosts_root(hosts: Machine) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    assert bench("host", "down", "example") == cli.Exit.OK
    outside = hosts.root / "outside"
    outside.mkdir()
    shutil.copy(hosts.home() / "host.json", outside / "host.json")

    assert bench("host", "down", "../../outside", "--purge") == cli.Exit.USAGE
    assert outside.is_dir()


def test_a_host_whose_store_has_no_credential_table_is_refused_and_still_goes_down_clean(
    hosts: Machine, caplog: pytest.LogCaptureFixture
) -> None:
    hosts.fake(credential_table=False)

    assert bench("host", "up", hosts.arm) == cli.Exit.REFUSED
    assert "store credentials differently" in caplog.text
    assert "cleaning up failed too" not in caplog.text
    assert bench("host", "down", "example", "--purge") == cli.Exit.OK
    assert not hosts.home().exists()


def test_list_shows_each_hosts_state_and_whether_it_holds_a_credential_row(
    hosts: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    assert bench("host", "up", hosts.arm, "--name", "second") == cli.Exit.OK
    assert bench("host", "down", "second") == cli.Exit.OK
    capsys.readouterr()

    assert bench("host", "list") == cli.Exit.OK
    assert capsys.readouterr().out.splitlines() == [
        f"example: up, OpenCode {OPENCODE}, OMH commit {hosts.omh.commits[0][:12]}, 1 credential row",
        f"second: down, OpenCode {OPENCODE}, OMH commit {hosts.omh.commits[0][:12]}, 0 credential rows",
    ]


def test_a_host_whose_server_died_lists_as_stopped_and_goes_down_clean(
    hosts: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    pid = json.loads((hosts.home() / "host.json").read_text(encoding="utf-8"))["server"]["pid"]
    os.killpg(pid, signal.SIGKILL)
    deadline = time.monotonic() + GONE_WITHIN_S
    while bench_state(capsys) != "stopped" and time.monotonic() < deadline:
        time.sleep(0.05)

    assert bench("host", "down", "example") == cli.Exit.OK
    assert holding_the_key(host_store(hosts)) == []


def bench_state(capsys: pytest.CaptureFixture[str]) -> str:
    capsys.readouterr()
    bench("host", "list")
    return capsys.readouterr().out.split(",")[0].split(": ")[-1]


def test_up_stages_the_cli_with_bun_when_its_version_is_not_staged(
    hosts: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BENCH_PLANTED_SECRET", "x")
    write_json(hosts.bun / "fake-bun.json", {"cli": str(hosts.unstage_cli())})

    assert bench("host", "up", hosts.arm) == cli.Exit.OK
    versions = hosts.hosts / ".cli"
    assert [path.name for path in versions.iterdir()] == [OPENCODE]
    [call] = [call for call in hosts.bun_calls() if call["argv"][0] == "add"]
    assert call["argv"] == ["add", "--exact", f"@opencode/cli@{OPENCODE}", "--ignore-scripts"]
    assert (call["env"]["HOME"], call["env"]["BUN_INSTALL_CACHE_DIR"]) == (call["cwd"], str(versions / ".bun"))
    assert "BENCH_PLANTED_SECRET" not in call["env"]


def test_a_failed_install_of_the_cli_leaves_none_staged(hosts: Machine, caplog: pytest.LogCaptureFixture) -> None:
    hosts.unstage_cli()
    hosts.fail_bun()

    assert bench("host", "up", none_arm(hosts)) == cli.Exit.REFUSED
    assert f"bun add @opencode/cli@{OPENCODE} exited 1" in caplog.text
    assert list((hosts.hosts / ".cli").iterdir()) == []
    assert holding_the_key(host_store(hosts, "none-model-large")) == []
