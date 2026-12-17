"""`scripts/pilot.py`: each task is done once per run, from a clone that can push nowhere, and judged by its own check
and the hidden one; a question, a timeout and a failure of the host's each end as what they are; and one table compares
the arms. Run against the fake CLI in `tests/fake_opencode.py` and a fake `docker`, on a machine of the test's own."""

import json
import subprocess
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from replay_bench import cli
from replay_bench.adapters import proc

import pilot
from support import CLAUDE_PIN, GIT_ENV, PIN, PLANTED_KEY, Machine, bench, fakes, git, install_claude, write_json

IMAGE = "example@sha256:" + "0" * 64
HOST_QUESTION = f"{pilot.HOST_CANCELLED} this run cannot answer: The check still fails"
DOCKER = """#!/bin/sh
# `docker run --rm -v <tree>:/work -w /work -v <item>:/accept:ro …`, with no container. The running ones, which
# `docker ps` lists and `docker rm -f <id>` stops, are the lines of `docker.ps` beside it.
case $1 in
  run) cd "${4%:/work}" && exec sh "${8%:/accept:ro}/accept.sh" ;;
  ps) if [ -f "$0.ps" ]; then cat "$0.ps"; fi ;;
  rm) sed -i.old "/^$3 /d" "$0.ps" ;;
esac
"""


@pytest.fixture
def ready(machine: Machine) -> Iterator[Machine]:
    """Two arms, `v0` on an omh commit and `none` without, neither up yet, and one task: a repo with no greeting."""
    (machine.bun / "docker").write_text(DOCKER, encoding="utf-8")
    (machine.bun / "docker").chmod(0o755)
    machine.config(tools=["git", "docker"])
    machine.on_quest()
    text = machine.arm.read_text(encoding="utf-8")
    start, end = text.index("[omh]"), text.index("[model]")
    for name, arm in (("v0", text), ("none", text[:start] + text[end:])):
        path = machine.root / f"{name}.toml"
        path.write_text(arm.replace('"example"', f'"{name}"'), encoding="utf-8")
    add_item(machine, "greet")
    yield machine
    for pid in fakes(machine.root):
        proc.stop(pid, grace_s=10)


@pytest.fixture
def up(ready: Machine) -> Machine:
    """`ready`, with arm `none` up."""
    start(ready, "none")
    return ready


def start(machine: Machine, arm: str) -> None:
    assert bench("host", "up", machine.root / f"{arm}.toml") == cli.Exit.OK


def add_item(machine: Machine, name: str, accept: str = "grep -q hello greeting.txt") -> None:
    """A task `name`: its repo, whose `./check` wants a greeting of any text, and its folder."""
    repo, folder = machine.root / f"{name}-repo", machine.root / "items" / name
    git("init", "-q", "-b", "main", str(repo))
    (repo / "check").write_text("#!/bin/sh\ntest -s greeting.txt\n", encoding="utf-8")
    (repo / "check").chmod(0o755)
    (repo / ".gitignore").write_text("build/\n", encoding="utf-8")
    git("-C", str(repo), "add", "-A")
    git("-C", str(repo), "commit", "-q", "-m", "base")
    folder.mkdir(parents=True)
    (folder / "accept.sh").write_text(accept + "\n", encoding="utf-8")
    item = {"id": name, "repo": str(repo), "base_commit": git("-C", str(repo), "rev-parse", "HEAD")}
    item |= {"depth": "direct", "ask": "Say hello.", "image": IMAGE}
    lines = [*(f"{key} = {json.dumps(value)}" for key, value in item.items()), 'rubric = ["It says hello."]']
    (folder / "item.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(machine: Machine, *runs: str) -> int:
    return pilot.main([*runs, "--items", str(machine.root / "items")])


def lines(machine: Machine) -> list[pilot.Line]:
    return pilot.read_lines(out(machine))


def out(machine: Machine) -> Path:
    return machine.root / "data" / "pilot"


def calls(machine: Machine, host: str) -> list[dict[str, Any]]:
    """Each `opencode run` the host was asked for: its flags by name, its brief under `brief`, and under `beside` what
    the directory above its own held."""
    path = machine.home(host) / "state" / "fake-runs.jsonl"
    found = [json.loads(line) for line in path.read_text("utf-8").splitlines()] if path.exists() else []
    flags = [dict(zip(call["argv"][0:10:2], call["argv"][1:10:2], strict=True)) for call in found]
    return [own | {"brief": c["argv"][-1], "beside": c["beside"]} for own, c in zip(flags, found, strict=True)]


HELLO: dict[str, Any] = {"files": {"greeting.txt": "hello\n"}}


def test_each_arms_agent_gets_the_ask_and_its_final_tree_is_judged(
    up: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    start(up, "v0")
    up.fake(runs={"greet": HELLO | {"tool": {"command": "ls"}}})

    assert run(up, "none-1", "v0-1") == cli.Exit.OK

    assert [(call["--agent"], call["--model"], call["brief"]) for call in calls(up, "none") + calls(up, "v0")] == [
        ("build", PIN, "Say hello."),
        ("conductor", PIN, "Say hello."),
    ]
    none, v0 = lines(up)
    assert (none.run, none.item, none.ended, none.asked) == ("none-1", "greet", "done", None)
    assert (none.check, none.accept, none.check_changed, none.tool_calls) == (0, 0, False, 1)
    assert (none.input, none.output, none.usd) == (1000, 100, 0.0011)
    assert (none.omh, v0.run, v0.omh) == (None, "v0-1", up.omh.commits[0])
    assert "+hello" in (out(up) / "none-1" / "greet" / "final.diff").read_text(encoding="utf-8")
    assert "| none | 1 | 1/1 | 1/1 | 0 |" in capsys.readouterr().out


def test_starting_again_does_only_what_has_no_line(up: Machine) -> None:
    up.fake(runs={"greet": HELLO, "part": HELLO})
    assert run(up, "none-1") == cli.Exit.OK
    add_item(up, "part")

    assert run(up, "none-1", "none-2") == cli.Exit.OK

    assert [(line.run, line.item) for line in lines(up)] == [
        ("none-1", "greet"),
        ("none-1", "part"),
        ("none-2", "greet"),
        ("none-2", "part"),
    ]


def test_each_quest_starts_from_the_base_and_counts_its_own_tokens_alone(up: Machine) -> None:
    up.fake(runs={"greet": HELLO | {"files": {"greeting.txt": "hello\n", "left.txt": "over\n"}}})
    run(up, "none-1")
    up.fake(runs={"greet": {"files": {"other.txt": "x\n"}}})

    run(up, "none-2")

    assert [(line.check, line.accept, line.input) for line in lines(up)] == [(0, 0, 1000), (1, 2, 1000)]
    assert "left.txt" not in (out(up) / "none-2" / "greet" / "final.diff").read_text(encoding="utf-8")


def test_a_quest_finds_no_other_quests_work_and_nothing_of_the_judges(up: Machine) -> None:
    add_item(up, "part")
    up.fake(runs={"greet": {"files": {"../left.txt": "a file beside the clone\n"}}})

    run(up, "none-1", "none-2")

    assert [call["beside"] for call in calls(up, "none")] == [["greet"], ["part"], ["greet"], ["part"]]


def test_a_container_left_on_the_clone_is_stopped_before_its_tree_is_judged(up: Machine) -> None:
    running = up.home("none") / "bin" / "docker.ps"
    left = {str(running): f"c1 busy {up.home('none')}/work/pilot/part\n"}
    up.fake(runs={"greet": HELLO, "part": {"files": {"greeting.txt": "hello\n"} | left}})
    add_item(up, "part", accept=f"grep -q hello greeting.txt && ! test -s '{running}'")

    assert run(up, "none-1") == cli.Exit.OK

    assert [(line.item, line.accept) for line in lines(up)] == [("greet", 0), ("part", 0)]


def test_a_quest_that_leaves_a_server_running_keeps_its_line_and_stops_the_pilot(
    up: Machine, caplog: pytest.LogCaptureFixture
) -> None:
    running = up.home("none") / "bin" / "docker.ps"
    running.write_text("c1 mine \n", encoding="utf-8")
    up.fake(runs={"greet": {"files": {"greeting.txt": "hello\n", str(running): "c1 mine \nc2 trino \n"}}})
    add_item(up, "part")

    assert run(up, "none-1") == cli.Exit.FOUND

    assert [(line.item, line.accept) for line in lines(up)] == [("greet", 0)]
    assert "none-1: greet left trino running" in caplog.text
    assert running.read_text(encoding="utf-8") == "c1 mine \nc2 trino \n"


def test_a_question_of_omhs_ends_the_quest_as_asked_and_its_tree_is_judged(ready: Machine) -> None:
    start(ready, "v0")
    ready.fake(runs={"greet": HELLO | {"error": HOST_QUESTION}})

    assert run(ready, "v0-1") == cli.Exit.OK

    (line,) = lines(ready)
    assert (line.ended, line.asked, line.check, line.accept) == ("asked", "omh", 0, 0)


def test_a_question_of_the_agents_is_noted_though_its_quest_goes_on(up: Machine) -> None:
    up.fake(runs={"greet": HELLO | {"question": f"This run is not interactive, so {pilot.AGENT_CANCELLED}."}})

    assert run(up, "none-1") == cli.Exit.OK

    assert [(line.ended, line.asked) for line in lines(up)] == [("done", "agent")]


def test_a_quest_out_of_time_is_judged_and_its_session_stopped(up: Machine) -> None:
    up.fake(runs={"greet": HELLO | {"sleep": 30}})
    arm = up.root / "none.toml"
    arm.write_text(arm.read_text(encoding="utf-8").replace("timeout_s = 60", "timeout_s = 1"), encoding="utf-8")

    assert run(up, "none-1") == cli.Exit.OK

    assert [(line.ended, line.accept) for line in lines(up)] == [("timeout", 0)]
    assert (up.home("none") / "state" / "fake-interrupts").read_text(encoding="utf-8") == "ses_greet\n"


def test_a_failure_of_the_hosts_stops_the_pilot_and_costs_the_arm_nothing(
    up: Machine, caplog: pytest.LogCaptureFixture
) -> None:
    add_item(up, "part")
    up.fake(runs={"greet": {"error": "You've hit your usage limit"}})

    assert run(up, "none-1") == cli.Exit.FOUND

    assert (lines(up), len(calls(up, "none"))) == ([], 1)
    assert "usage limit" in caplog.text
    up.fake(runs={"greet": HELLO, "part": HELLO})
    assert run(up, "none-1") == cli.Exit.OK
    assert [line.item for line in lines(up)] == ["greet", "part"]
    assert "usage limit" in (out(up) / "none-1" / "greet.1" / "events.jsonl").read_text(encoding="utf-8")


def test_a_subagents_tokens_count(up: Machine) -> None:
    up.fake(runs={"greet": HELLO | {"subagent": {"input": 5, "output": 7, "reasoning": 2, "cache": {"read": 11}}}})

    run(up, "none-1")

    (line,) = lines(up)
    assert (line.input, line.cache_read, line.output, line.tokens) == (1005, 11, 109, 1125)


def test_a_clone_can_push_nowhere(up: Machine) -> None:
    run(up, "none-1")
    work, repo = up.home("none") / "work" / "pilot" / "greet", up.root / "greet-repo"
    (work / "near").symlink_to(repo)

    paths = [str(repo), f"file://{repo}", "near"]
    for address in [*paths, "http://host.invalid/b.git", "https://host.invalid/b.git", "me@host.invalid:b.git"]:
        push = subprocess.run(
            ["git", "-C", str(work), "push", address, "HEAD:x"],
            env=GIT_ENV,  # in a git hook of a linked worktree, the test's own names that worktree's repo
            capture_output=True,
            text=True,
            check=False,
        )
        assert (push.returncode, "/dev/null/no-push/" in push.stderr) == (128, True), address
    assert (git("-C", str(work), "remote"), git("-C", str(repo), "branch", "--list", "x")) == ("", "")


def test_an_edited_check_does_not_judge_its_own_tree(up: Machine) -> None:
    up.fake(runs={"greet": {"files": {"check": "#!/bin/sh\nexit 0\n"}}})

    run(up, "none-1")

    assert [(line.check, line.check_changed) for line in lines(up)] == [(1, True)]


def test_a_task_whose_accept_passes_at_the_base_starts_no_quest(up: Machine, caplog: pytest.LogCaptureFixture) -> None:
    add_item(up, "done", accept="exit 0")

    assert run(up, "none-1") == cli.Exit.FOUND

    assert "done: accept.sh passes at the base" in caplog.text
    assert calls(up, "none") == []


def test_no_evidence_holds_the_hosts_key(up: Machine) -> None:
    up.fake(runs={"greet": {"files": {"greeting.txt": f"hello {PLANTED_KEY}\n"}, "tool": {"command": PLANTED_KEY}}})

    run(up, "none-1")

    kept = [path for path in (out(up) / "none-1").rglob("*") if path.is_file()]
    assert {path.name for path in kept} >= {"events.jsonl", "final.diff"}
    assert [path.name for path in kept if PLANTED_KEY in path.read_text(encoding="utf-8")] == []


def test_a_run_past_its_arms_budget_starts_no_quest(up: Machine, caplog: pytest.LogCaptureFixture) -> None:
    add_item(up, "part")
    up.fake(runs={"greet": HELLO | {"steps": [{"cost": 0, "tokens": {"input": 1_000_000, "output": 1}}]}})

    assert run(up, "none-1") == cli.Exit.FOUND

    assert [line.item for line in lines(up)] == ["greet"]
    assert "none-1 has spent $1.00" in caplog.text


def test_arms_that_differ_in_more_than_omh_are_refused(up: Machine, caplog: pytest.LogCaptureFixture) -> None:
    start(up, "v0")
    arm = up.root / "none.toml"
    arm.write_text(arm.read_text(encoding="utf-8").replace("timeout_s = 60", "timeout_s = 61"), encoding="utf-8")

    assert run(up, "none-1", "v0-1") == cli.Exit.USAGE

    assert "differ in limits, not only in OMH" in caplog.text


def test_hosts_that_run_different_claude_codes_are_refused(ready: Machine, caplog: pytest.LogCaptureFixture) -> None:
    ready.on_claude()
    ready.config(tools=["git", "docker"], claude_token=str(ready.token))
    on_path = ready.bun / "claude"
    for arm, version in (("none", "2.1.326"), ("v0", "2.1.999")):
        path = ready.root / f"{arm}.toml"
        path.write_text(path.read_text(encoding="utf-8").replace(PIN, CLAUDE_PIN), encoding="utf-8")
        installed = ready.root / f"claude-{version}"
        install_claude(installed)
        write_json(installed / "fake-claude.json", {"version": version})
        on_path.unlink()
        on_path.symlink_to(installed / "claude")
        start(ready, arm)

    assert run(ready, "none-1", "v0-1") == cli.Exit.FOUND

    assert "host none runs Claude Code 2.1.326 and host v0 2.1.999" in caplog.text
    assert lines(ready) == []


def test_a_run_not_named_for_an_arm_is_refused(ready: Machine, caplog: pytest.LogCaptureFixture) -> None:
    assert run(ready, "none") == cli.Exit.USAGE
    assert "name it <arm>-<n>" in caplog.text


@pytest.mark.parametrize(
    ("old", "new", "says"),
    [
        ('id = "greet"', 'id = "other"', "its folder's name is not"),
        (f'image = "{IMAGE}"', 'image = "example:latest"', "image must be pinned"),
        ('depth = "direct"\n', "", "its keys must be"),
    ],
)
def test_a_task_the_pilot_cannot_trust_is_refused(
    ready: Machine, old: str, new: str, says: str, caplog: pytest.LogCaptureFixture
) -> None:
    path = ready.root / "items" / "greet" / "item.toml"
    path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")

    assert run(ready, "none-1") == cli.Exit.USAGE
    assert says in caplog.text


def test_every_task_in_this_repo_reads() -> None:
    assert len(pilot.read_items(pilot.TUTORIALS)) == len(list(pilot.TUTORIALS.iterdir()))


def test_the_table_gives_each_arms_medians_and_each_items_ratios_to_the_first() -> None:
    done = pilot.Line(
        run="none-1",
        item="a",
        seconds=100,
        input=10,
        cache_read=900,
        cache_write=80,
        output=10,
        usd=0.5,
        tool_calls=10,
        ended="done",
        asked=None,
        check=0,
        accept=1,
        check_changed=False,
        model=PIN,
        omh=None,
    )
    second = replace(done, item="b", seconds=300, cache_read=2900, usd=1.5, tool_calls=30, accept=0)
    v0 = replace(done, run="v0-1", seconds=125, accept=0, ended="asked", asked="omh")
    later = replace(v0, run="v0-69-1", seconds=110, ended="done", asked=None)
    unmatched = replace(later, item="c", seconds=40)
    gone = replace(done, item="replaced", seconds=9000)

    assert pilot.table([done, second, v0, later, unmatched, gone], ["a", "b", "c"]) == [
        "| Arm | Quests | Check | Accept | Asked | Seconds | Tokens | USD | Tool calls |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        "| none | 2 | 2/2 | 1/2 | 0 | 200 | 2,000 | 1.00 | 20 |",
        "| v0 | 1 | 1/1 | 1/1 | 1 | 125 | 1,000 | 0.50 | 10 |",
        "| v0-69 | 2 | 2/2 | 2/2 | 0 | 75 | 1,000 | 0.50 | 10 |",
        "",
        "Each item, none → v0 → v0-69, medians over an arm's runs:",
        "",
        "| Item | Check | Accept | Seconds | Tokens | USD | Tool calls |",
        "| --- | --- | --- | --- | --- | --- | --- |",
        "| a | 1/1 → 1/1 → 1/1 | 0/1 → 1/1 → 1/1 | 100 → 125 (1.25x) → 110 (1.10x) "
        "| 1,000 → 1,000 (1.00x) → 1,000 (1.00x) | 0.50 → 0.50 (1.00x) → 0.50 (1.00x) | 10 → 10 (1.00x) → 10 (1.00x) |",
        "| b | 1/1 | 1/1 | 300 | 3,000 | 1.50 | 30 |",
        "| c | 1/1 | 1/1 | 40 | 1,000 | 0.50 | 10 |",
    ]
