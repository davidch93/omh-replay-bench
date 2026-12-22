"""`bench run`: every item of a run ends in one typed outcome from its planted cause; a run stopped short says which
items it owes and runs only those again, on a host that still serves what the run began on; and no field path or key
reaches what the run keeps. Run against the fake CLI in `tests/fake_opencode.py`, on a machine of the test's own."""

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from replay_bench import cli, config
from replay_bench.adapters import proc
from replay_bench.roles import reviewer

from support import (
    PIN,
    PLANTED_KEY,
    PLANTED_TOKEN,
    Kit,
    Machine,
    bench,
    fakes,
    git,
    holding_the_token,
    seed_set,
    write_json,
)

KEYS = ("widgets-1", "widgets-2")
GONE_WITHIN_S = 10.0
STARTED_WITHIN_S = 30.0


@pytest.fixture
def up(machine: Machine, kit: Kit) -> Iterator[Machine]:
    """A host up for the machine's arm, and set `first` of two items, each labelled with one defect. Every process a
    host of the test started is stopped at its end, so no fake outlives a failing test."""
    with host_up(machine, kit):
        yield machine


@pytest.fixture
def up_on_claude(machine: Machine, kit: Kit) -> Iterator[Machine]:
    """`up`, with the machine's arm on the maintainer's Claude subscription."""
    machine.on_claude()
    with host_up(machine, kit):
        yield machine


@pytest.fixture
def up_on_critic(machine: Machine, kit: Kit) -> Iterator[Machine]:
    """`up`, with the machine's arm a critic's."""
    machine.on_critic()
    with host_up(machine, kit):
        yield machine


@contextmanager
def host_up(machine: Machine, kit: Kit) -> Generator[None]:
    for key in KEYS:
        kit.item(key, [kit.defect("D1")])
    seed_set(kit)
    assert bench("host", "up", machine.arm) == cli.Exit.OK
    try:
        yield
    finally:
        for pid in fakes(machine.root):
            proc.stop(pid, grace_s=GONE_WITHIN_S)


@contextmanager
def running_in_another_process(machine: Machine) -> Generator[subprocess.Popen[bytes]]:
    """`bench run` of run `r1` in a process of its own, once its role has started `widgets-1`, which the test plants
    to sleep. The process is stopped by SIGINT at the end, unless the test ended it."""
    started = machine.home() / "state" / "fake-run-widgets-1.started"
    command = ["-c", "import sys; from replay_bench.cli import main; sys.exit(main(sys.argv[1:]))"]
    with subprocess.Popen(
        [sys.executable, *command, "run", str(machine.arm), "r1", "--set", "first"],
        env=os.environ.copy(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) as running:
        try:
            deadline = time.monotonic() + STARTED_WITHIN_S
            while not started.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert started.exists()
            yield running
        finally:
            if running.poll() is None:
                running.send_signal(signal.SIGINT)
                running.wait(timeout=GONE_WITHIN_S + STARTED_WITHIN_S)


def arm(machine: Machine, **limits: object) -> Path:
    """The machine's arm with `limits` replacing or adding `[limits]` keys: the arm's last table, so an added key goes
    at its end. Only its limits differ, so its host serves it as it serves the machine's arm."""
    text = machine.arm.read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if line.split(" = ", 1)[0] not in limits]
    lines += [f"{key} = {json.dumps(value)}" for key, value in limits.items()]
    path = machine.root / f"arm-{'-'.join(limits) or 'same'}.toml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def plant(machine: Machine, **runs: dict[str, Any]) -> None:
    """What the fake's `run` streams for each item key given, as `fake_opencode.run` reads it."""
    machine.fake(runs={key.replace("_", "-"): plan for key, plan in runs.items()})


def run(machine: Machine, *argv: str | Path, run_id: str = "r1", arm_path: Path | None = None) -> int:
    return bench("run", arm_path or machine.arm, run_id, "--set", "first", *argv)


def findings(machine: Machine, key: str, run_id: str = "r1") -> dict[str, Any]:
    return json.loads((machine.root / "data" / "runs" / run_id / f"{key}.findings.json").read_text(encoding="utf-8"))


def outcomes(machine: Machine, run_id: str = "r1") -> dict[str, str]:
    return {key: findings(machine, key, run_id)["outcome"] for key in KEYS}


def calls(machine: Machine, host: str = "example") -> list[dict[str, Any]]:
    """Each `run` the fake of host `host` was called for, in order."""
    path = machine.home(host) / "state" / "fake-runs.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def ran(machine: Machine, host: str = "example") -> list[str]:
    """The item keys the fake of host `host` ran, in order."""
    return [call["argv"][call["argv"].index("--title") + 1].rsplit("/", 1)[1] for call in calls(machine, host)]


def test_a_run_records_each_items_findings_and_what_it_ran_on(up: Machine) -> None:
    assert run(up) == cli.Exit.OK

    recorded = findings(up, "widgets-1")
    assert recorded["outcome"] == "ok"
    assert recorded["findings"] == [
        {"id": "F1", "statement": "parse() drops a last blank line", "where": ["a.txt:1"], "severity": "low"}
    ]
    assert (recorded["steps"], recorded["tokens_in"], recorded["tokens_out"]) == (1, 1000, 100)
    assert recorded["list_cost_usd"] == pytest.approx(0.0011)  # $1 a million tokens of each kind
    manifest = json.loads((up.root / "data" / "runs" / "r1" / "manifest.json").read_text(encoding="utf-8"))
    facts = manifest["ran"]
    assert (facts["opencode"], facts["omh"], facts["model"], facts["agent"]) == (
        "2.5.1",
        {"commit": up.omh.commits[0]},
        "example-gateway/model-large#high",
        "reviewer",
    )
    assert (manifest["step_bound"], [covered["id"] for covered in manifest["sets"]]) == (50, ["first"])


def test_each_item_runs_its_role_in_a_fresh_checkout_of_its_reviewed_head(up: Machine, kit: Kit) -> None:
    assert run(up) == cli.Exit.OK

    call = calls(up)[0]
    checkout = up.home() / "work" / "r1" / "widgets-1"
    url = json.loads((up.home() / "host.json").read_text(encoding="utf-8"))["server"]["url"]
    brief = (up.root / "data" / "runs" / "r1" / "widgets-1.prompt.md").read_text(encoding="utf-8")
    assert (call["cwd"], call["password"]) == (str(checkout), True)
    flags = ["--server", url, "--agent", "reviewer", "--model", PIN, "--format", "json", "--title", "r1/widgets-1"]
    assert call["argv"] == [*flags, "--auto", brief]
    assert f"repository at `{checkout}`" in brief
    assert git("-C", str(checkout), "rev-parse", "HEAD") == kit.repo.head
    assert git("-C", str(checkout), "rev-parse", "--abbrev-ref", "HEAD") == "fix/trailing-lines"
    assert git("-C", str(checkout), "rev-parse", "main") == kit.repo.base
    assert git("-C", str(checkout), "status", "--porcelain") == ""


@pytest.mark.parametrize(
    ("planted", "limits", "expected"),
    [
        ({"reply": "I found nothing worth listing."}, {}, {"widgets-1": "unparsed", "widgets-2": "ok"}),
        ({"sleep": 30}, {"timeout_s": 1}, {"widgets-1": "timeout", "widgets-2": "ok"}),
        (
            {"error": "Could not reach server at http://127.0.0.1:1: ECONNREFUSED: Unable to connect."},
            {},
            {"widgets-1": "infra", "widgets-2": "ok"},
        ),
    ],
    ids=["no-json-block", "past-the-timeout", "refused-connection"],
)
def test_an_item_ends_in_the_outcome_its_planted_cause_gives_and_the_run_goes_on(
    up: Machine, planted: dict[str, Any], limits: dict[str, object], expected: dict[str, str]
) -> None:
    plant(up, widgets_1=planted)

    exited = run(up, arm_path=arm(up, **limits))

    assert outcomes(up) == expected
    assert exited == (cli.Exit.OK if "unparsed" in expected.values() else cli.Exit.FOUND)


def test_once_the_budget_is_spent_the_running_item_finishes_and_no_other_starts(
    up: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    plant(up, widgets_1={"steps": [{"cost": 0, "tokens": {"input": 2_000_000, "output": 0}}]})  # $2 of a $1 budget

    assert run(up) == cli.Exit.FOUND
    assert outcomes(up) == {"widgets-1": "ok", "widgets-2": "not-run"}
    assert ran(up) == ["widgets-1"]
    assert "the budget of $1 is spent" in capsys.readouterr().out


def test_a_step_booked_on_a_provider_that_books_zero_aborts_the_run_and_interrupts_its_session(up: Machine) -> None:
    up.config(booked_zero=("example-gateway",))
    plant(up, widgets_1={"steps": [{"cost": 0.01, "tokens": {"input": 10, "output": 1}}], "sleep": 30})

    assert run(up) == cli.Exit.FOUND
    assert outcomes(up) == {"widgets-1": "aborted", "widgets-2": "not-run"}
    assert (up.home() / "state" / "fake-interrupts").read_text(encoding="utf-8").split() == ["ses_widgets-1"]
    assert findings(up, "widgets-1")["cost_usd"] == pytest.approx(0.01)


def test_running_a_stopped_run_again_runs_only_the_items_it_owes(up: Machine) -> None:
    plant(up, widgets_1={"sleep": 30})
    assert run(up, arm_path=arm(up, timeout_s=1)) == cli.Exit.FOUND
    plant(up)

    assert run(up) == cli.Exit.OK
    assert outcomes(up) == {"widgets-1": "ok", "widgets-2": "ok"}
    assert ran(up) == ["widgets-1", "widgets-2", "widgets-1"]


def test_running_an_item_again_keeps_its_earlier_attempt_aside(up: Machine) -> None:
    plant(up, widgets_1={"sleep": 30})
    assert run(up, arm_path=arm(up, timeout_s=1)) == cli.Exit.FOUND
    plant(up)

    assert run(up) == cli.Exit.OK
    attempt = up.root / "data" / "runs" / "r1" / "attempts" / "widgets-1"
    assert json.loads((attempt / "1.findings.json").read_text(encoding="utf-8"))["outcome"] == "timeout"
    assert sorted(path.name for path in attempt.iterdir()) == ["1.events.jsonl", "1.findings.json", "1.prompt.md"]
    assert findings(up, "widgets-1")["outcome"] == "ok"


def test_a_resume_counts_what_every_earlier_attempt_spent(up: Machine, capsys: pytest.CaptureFixture[str]) -> None:
    plant(up, widgets_1={"steps": [{"cost": 0, "tokens": {"input": 2_000_000, "output": 0}}], "sleep": 30})  # $2 a go
    stopped = arm(up, timeout_s=1, budget_usd=3)
    assert run(up, arm_path=stopped) == cli.Exit.FOUND
    assert run(up, arm_path=stopped) == cli.Exit.FOUND  # $2 of $3 spent: widgets-1 starts again, and spends $2 more
    capsys.readouterr()

    assert run(up, arm_path=stopped) == cli.Exit.FOUND
    assert ran(up) == ["widgets-1", "widgets-2", "widgets-1"]
    out = capsys.readouterr().out
    assert "the budget of $3 is spent" in out
    assert "$4.00 at list price" in out


def test_a_run_that_owes_items_names_the_command_that_runs_them(
    up: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    plant(up, widgets_1={"sleep": 30})
    stopped = arm(up, timeout_s=1)

    assert bench("run", stopped, "r1", "--host", "example", "--set", "first") == cli.Exit.FOUND
    assert f"1 items owed: bench run {stopped} r1 --host example again" in capsys.readouterr().out


def test_force_runs_the_scored_items_again_too(up: Machine) -> None:
    assert run(up) == cli.Exit.OK

    assert run(up, "--force") == cli.Exit.OK
    assert ran(up) == [*KEYS, *KEYS]


def test_a_host_that_serves_another_model_than_the_arm_pins_is_refused_and_starts_nothing(
    up: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    up.fake(model="example-gateway/model-small")

    assert run(up) == cli.Exit.REFUSED
    assert calls(up) == []
    assert "model-differs" in capsys.readouterr().out


def test_an_item_whose_pinned_model_the_host_does_not_list_ends_infra_and_never_on_another_models_reply(
    up: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    up.fake(unlisted=True)

    assert run(up) == cli.Exit.FOUND
    assert outcomes(up) == {"widgets-1": "infra", "widgets-2": "infra"}
    assert f"Model unavailable: {PIN}" in capsys.readouterr().out


def test_resuming_on_a_host_whose_served_prompt_changed_is_refused_and_starts_nothing(
    up: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    plant(up, widgets_1={"sleep": 30})
    assert run(up, arm_path=arm(up, timeout_s=1)) == cli.Exit.FOUND
    up.fake(system="You are another reviewer.")

    assert run(up) == cli.Exit.REFUSED
    assert ran(up) == ["widgets-1", "widgets-2"]
    assert "facts-differ: system prompt: ran" in capsys.readouterr().out


def test_resuming_under_another_claude_code_is_refused_and_starts_nothing(
    up_on_claude: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine = up_on_claude
    plant(machine, widgets_1={"sleep": 30})
    assert run(machine, arm_path=arm(machine, timeout_s=1)) == cli.Exit.FOUND
    write_json(machine.bun / "fake-claude.json", {"version": "2.1.999"})

    assert run(machine) == cli.Exit.REFUSED
    assert ran(machine) == ["widgets-1", "widgets-2"]
    assert "facts-differ: Claude Code: ran 2.1.326, now 2.1.999" in capsys.readouterr().out


def test_a_run_whose_hosts_claude_code_is_gone_starts_nothing_and_says_to_build_the_host_again(
    up_on_claude: Machine, caplog: pytest.LogCaptureFixture
) -> None:
    (up_on_claude.bun / "claude").unlink()

    assert run(up_on_claude) == cli.Exit.FOUND
    assert ran(up_on_claude) == []
    assert "cannot run the Claude Code it came up with" in caplog.text


def test_resuming_once_this_tool_briefs_a_kept_item_otherwise_is_refused_and_starts_nothing(
    up: Machine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    plant(up, widgets_1={"sleep": 30})
    assert run(up, arm_path=arm(up, timeout_s=1)) == cli.Exit.FOUND
    monkeypatch.setattr(reviewer, "SUBAGENT_PREFACE", "You are a reviewer spawned by another session.\n")

    assert run(up) == cli.Exit.REFUSED
    assert ran(up) == ["widgets-1", "widgets-2"]
    assert "widgets-2: brief-differs" in capsys.readouterr().out


def test_resuming_a_run_whose_findings_file_does_not_parse_is_refused_and_starts_nothing(
    up: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    plant(up, widgets_1={"sleep": 30})
    assert run(up, arm_path=arm(up, timeout_s=1)) == cli.Exit.FOUND
    (up.root / "data" / "runs" / "r1" / "widgets-1.findings.json").write_text("{", encoding="utf-8")
    plant(up)

    assert run(up) == cli.Exit.FOUND
    assert ran(up) == ["widgets-1", "widgets-2"]
    assert "widgets-1.findings.json: unreadable" in capsys.readouterr().out


def test_resuming_on_another_host_that_serves_the_same_keeps_the_items_briefed_on_the_first(up: Machine) -> None:
    plant(up, widgets_1={"sleep": 30})
    assert run(up, arm_path=arm(up, timeout_s=1)) == cli.Exit.FOUND
    plant(up)
    other = up.root / "other.toml"
    other.write_text(up.arm.read_text(encoding="utf-8").replace('name = "example"', 'name = "other"'), "utf-8")
    assert bench("host", "up", other) == cli.Exit.OK

    assert bench("run", other, "r1") == cli.Exit.OK
    assert ran(up) == ["widgets-1", "widgets-2"]
    assert ran(up, "other") == ["widgets-1"]


def test_a_critic_is_sent_what_its_omh_commit_prints_and_its_defects_are_the_findings(
    up_on_critic: Machine, kit: Kit
) -> None:
    defect = {"path": "a.txt", "line": 1, "severity": "blocking", "why": "It drops the last line."}
    plant(up_on_critic, widgets_1={"reply": f"```json\n{json.dumps({'defects': [defect]})}\n```"})

    assert run(up_on_critic) == cli.Exit.OK

    argv = calls(up_on_critic)[0]["argv"]
    assert argv[argv.index("--agent") + 1] == "critic"
    assert argv[-1].startswith(f"Review {kit.repo.base}, now 'head\\n', asked: ")
    assert findings(up_on_critic, "widgets-1")["findings"] == [
        {"id": "F1", "statement": "It drops the last line.", "where": ["a.txt:1"], "severity": "high"}
    ]
    printing = [call for call in up_on_critic.bun_calls() if call["argv"][:2] == ["run", "critic-brief"]]
    assert {call["cwd"] for call in printing} == {str(up_on_critic.hosts / ".omh" / up_on_critic.omh.commits[0])}


def test_resuming_a_critics_run_keeps_the_items_its_commit_still_briefs_the_same(up_on_critic: Machine) -> None:
    plant(up_on_critic, widgets_1={"sleep": 30})
    assert run(up_on_critic, arm_path=arm(up_on_critic, timeout_s=1)) == cli.Exit.FOUND
    plant(up_on_critic)

    assert run(up_on_critic) == cli.Exit.OK
    assert ran(up_on_critic) == ["widgets-1", "widgets-2", "widgets-1"]


@pytest.mark.parametrize(
    ("brief", "says"),
    [(None, 'Script not found "critic-brief"'), ({"message": "Review."}, "schema: is required")],
    ids=["a-commit-with-no-script", "another-shape"],
)
def test_a_critics_run_whose_commit_prints_no_brief_starts_nothing(
    up_on_critic: Machine, brief: object, says: str, caplog: pytest.LogCaptureFixture
) -> None:
    write_json(up_on_critic.bun / "fake-bun.json", {"brief": brief})

    assert run(up_on_critic) == cli.Exit.FOUND
    assert calls(up_on_critic) == []
    assert says in caplog.text


def test_a_run_any_round_grades_is_never_written_again(up: Machine) -> None:
    assert run(up) == cli.Exit.OK
    grades = up.root / "data" / "rounds" / "round-1" / "matches" / "r1" / "grades.json"
    grades.parent.mkdir(parents=True)
    grades.write_text("{}", encoding="utf-8")

    assert run(up, "--force") == cli.Exit.REFUSED
    assert ran(up) == list(KEYS)


def test_a_pilot_starts_only_its_items_and_projects_the_full_runs_cost(
    up: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    plant(up, widgets_1={"steps": [{"cost": 0, "tokens": {"input": 250_000, "output": 0}}]})  # $0.25 at list price

    assert run(up, "--pilot", "1") == cli.Exit.OK
    assert outcomes(up) == {"widgets-1": "ok", "widgets-2": "not-run"}
    assert "the full run projects to $0.50 at list price, from 1 items" in capsys.readouterr().out

    assert run(up) == cli.Exit.OK
    assert ran(up) == list(KEYS)


def test_a_tool_call_that_names_the_corpora_directory_is_named_in_leak_paths(up: Machine) -> None:
    plant(up, widgets_1={"tool": {"filePath": f"/mnt/backup/{config.CORPORA}/sets/first/labels.json"}})

    assert run(up) == cli.Exit.OK
    assert findings(up, "widgets-1")["leak_paths"] == [config.CORPORA]
    assert findings(up, "widgets-2")["leak_paths"] == []


def test_an_item_whose_role_reached_its_own_field_repo_ends_contaminated_and_is_owed(up: Machine) -> None:
    plant(up, widgets_1={"tool": {"path": f"{up.field_root}/widgets/a.txt"}})

    assert run(up) == cli.Exit.FOUND
    assert outcomes(up) == {"widgets-1": "contaminated", "widgets-2": "ok"}


def test_resuming_runs_again_a_scored_item_whose_recorded_events_show_its_role_reached_its_own_field_repo(
    up: Machine,
) -> None:
    assert run(up) == cli.Exit.OK
    read = {"tool": "read", "state": {"input": {"path": f"{up.field_root}/widgets/a.txt"}, "output": "head"}}
    with (up.root / "data" / "runs" / "r1" / "widgets-1.events.jsonl").open("a", encoding="utf-8") as events:
        events.write(json.dumps({"type": "tool_use", "sessionID": "ses_widgets-1", "part": read}) + "\n")

    assert run(up) == cli.Exit.OK
    assert ran(up) == ["widgets-1", "widgets-2", "widgets-1"]


def test_resuming_a_run_whose_kept_items_events_file_does_not_parse_is_refused_and_starts_nothing(
    up: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(up) == cli.Exit.OK
    (up.root / "data" / "runs" / "r1" / "widgets-1.events.jsonl").write_text("{\n", encoding="utf-8")

    assert run(up) == cli.Exit.FOUND
    assert ran(up) == list(KEYS)
    assert "widgets-1.events.jsonl: unreadable" in capsys.readouterr().out


def test_an_event_holding_the_hosts_key_is_kept_only_redacted(up: Machine) -> None:
    plant(up, widgets_1={"tool": {"command": f"echo {PLANTED_KEY}"}})

    assert run(up) == cli.Exit.OK
    events = (up.root / "data" / "runs" / "r1" / "widgets-1.events.jsonl").read_text(encoding="utf-8")
    assert (PLANTED_KEY in events, "<the host's credential key>" in events) == (False, True)
    assert findings(up, "widgets-1")["leak_paths"] == ["the host's credential key"]


def test_a_run_on_claude_keeps_the_setup_token_out_of_its_events_records_and_commands(up_on_claude: Machine) -> None:
    machine = up_on_claude
    plant(machine, widgets_1={"tool": {"command": f"echo {PLANTED_TOKEN}"}})

    assert run(machine) == cli.Exit.OK
    assert findings(machine, "widgets-1")["leak_paths"] == ["the host's credential key"]
    assert holding_the_token(machine.root / "data") == []
    assert holding_the_token(machine.home()) == ["claude-token"]
    assert [call["token"] for call in calls(machine)] == [False, False]  # the server alone signs in


def test_the_roles_gh_answers_with_the_items_issue_as_it_stood_and_refuses_the_rest(up: Machine) -> None:
    plant(up, widgets_1={"gh": ["issue", "view", "7"]}, widgets_2={"gh": ["pr", "view", "12"]})

    assert run(up) == cli.Exit.OK
    runs = up.root / "data" / "runs" / "r1"
    assert "parse() drops the last line" in (runs / "widgets-1.events.jsonl").read_text(encoding="utf-8")
    assert "only `gh issue view <number>`" in (runs / "widgets-2.events.jsonl").read_text(encoding="utf-8")


def test_a_quests_arm_is_sent_to_the_ship_script(machine: Machine, caplog: pytest.LogCaptureFixture) -> None:
    machine.on_quest()

    assert run(machine) == cli.Exit.USAGE
    assert "run scripts/ship.py" in caplog.text


def test_a_run_running_in_another_process_is_refused_and_starts_nothing(up: Machine) -> None:
    plant(up, widgets_1={"sleep": 60})
    with running_in_another_process(up):
        assert run(up) == cli.Exit.REFUSED
        assert ran(up) == ["widgets-1"]


def test_a_brief_that_would_name_another_field_repo_stops_the_run_before_any_item(up: Machine, kit: Kit) -> None:
    item = kit.path / "items" / "widgets-2" / "item.json"
    doc = json.loads(item.read_text(encoding="utf-8"))
    doc["quests"][0]["ask"] += f" See {up.field_root}/other-repo/a.py."
    item.write_text(json.dumps(doc), encoding="utf-8")
    seed_set(kit, "second")

    assert bench("run", up.arm, "r1", "--set", "second") == cli.Exit.FOUND
    assert calls(up) == []


def test_sigint_stops_the_run_leaving_no_client_running_and_every_item_recorded(up: Machine) -> None:
    plant(up, widgets_1={"sleep": 60})
    with running_in_another_process(up) as running:
        running.send_signal(signal.SIGINT)
        assert running.wait(timeout=GONE_WITHIN_S + STARTED_WITHIN_S) == cli.Exit.FOUND

    assert fakes(up.root, " run --server ") == []
    assert outcomes(up) == {"widgets-1": "aborted", "widgets-2": "not-run"}
    assert (up.home() / "state" / "fake-interrupts").read_text(encoding="utf-8").split() == ["ses_widgets-1"]
