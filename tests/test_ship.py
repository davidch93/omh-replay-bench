"""`scripts/ship.py`: each task is done once per run, from a clone that can push to its own remote and nowhere else;
what reached that remote is judged by its own check and the hidden one; a question, a timeout and a failure of the
host's each end as what they are; and one table compares the arms. Run against the fake CLI in
`tests/fake_opencode.py` and a fake `docker`, on a machine of the test's own."""

import json
import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from replay_bench import cli
from replay_bench.adapters import proc

import ship
from support import CLAUDE_PIN, GIT_ENV, PIN, PLANTED_KEY, Machine, bench, fakes, git, install_claude, write_json

IMAGE = "example@sha256:" + "0" * 64
HOST_QUESTION = f"{ship.HOST_CANCELLED} this run cannot answer: The check still fails"
DOCKER = """#!/bin/sh
# `docker run --rm -v <tree>:/work -w /work -v <item>:/accept:ro …`, with no container. The running ones, which
# `docker ps` lists and `docker rm -f <id>` stops, are the lines of `docker.ps` beside it. `docker.trees` there
# gets a line for each run: the tree it mounts.
case $1 in
  run) echo "$4" >> "$0.trees"; cd "${4%:/work}" && exec sh "${8%:/accept:ro}/accept.sh" ;;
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


def add_item(
    machine: Machine, name: str, accept: str = "grep -q hello greeting.txt", folder: str = "items", **known: str
) -> None:
    """A task `name` in `folder`: its repo, whose `./check` wants a greeting of any text, and what `item.toml` holds.
    Each of `known`, `refused` and `fix`, is a commit after the base, with that greeting."""
    repo, item_folder = machine.root / f"{name}-repo", machine.root / folder / name
    git("init", "-q", "-b", "main", str(repo))
    (repo / "check").write_text("#!/bin/sh\ntest -s greeting.txt\n", encoding="utf-8")
    (repo / "check").chmod(0o755)
    (repo / ".gitignore").write_text("build/\n", encoding="utf-8")
    git("-C", str(repo), "add", "-A")
    git("-C", str(repo), "commit", "-q", "-m", "base")
    item_folder.mkdir(parents=True)
    (item_folder / "accept.sh").write_text(accept + "\n", encoding="utf-8")
    item = {"id": name, "repo": str(repo), "base_commit": git("-C", str(repo), "rev-parse", "HEAD")}
    for key, greeting in known.items():
        (repo / "greeting.txt").write_text(greeting, encoding="utf-8")
        git("-C", str(repo), "add", "-A")
        git("-C", str(repo), "commit", "-q", "--allow-empty", "-m", key)
        item[key] = git("-C", str(repo), "rev-parse", "HEAD")
    item |= {"depth": "direct", "ask": "Say hello.", "image": IMAGE}
    lines = [*(f"{key} = {json.dumps(value)}" for key, value in item.items()), 'rubric = ["It says hello."]']
    (item_folder / "item.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(machine: Machine, *runs: str, folders: tuple[str, ...] = ("items",)) -> int:
    return ship.main([*runs, *(arg for name in folders for arg in ("--items", str(machine.root / name)))])


def lines(machine: Machine) -> list[ship.Line]:
    return ship.read_lines(out(machine))


def out(machine: Machine) -> Path:
    return machine.root / "data" / "ship"


def calls(machine: Machine, host: str) -> list[dict[str, Any]]:
    """Each `opencode run` the host was asked for: its flags by name, its brief under `brief`, and under `beside` what
    the directory above its own held."""
    path = machine.home(host) / "state" / "fake-runs.jsonl"
    found = [json.loads(line) for line in path.read_text("utf-8").splitlines()] if path.exists() else []
    flags = [dict(zip(call["argv"][0:10:2], call["argv"][1:10:2], strict=True)) for call in found]
    return [own | {"brief": c["argv"][-1], "beside": c["beside"]} for own, c in zip(flags, found, strict=True)]


HELLO: dict[str, Any] = {"files": {"greeting.txt": "hello\n"}}
ASK = f"Say hello.\n\n{ship.PUSH}"
COMMIT = ["git", "commit", "-q", "-m", "work"]
PUSHED: dict[str, Any] = {"shell": [["git", "add", "-A"], COMMIT, ["git", "push", "-q", "origin", "main"]]}
"""What an agent that does as the ask says runs last: it commits what it wrote, and pushes it. It names no author:
a host's home has none, and the clone's own is what lets the commit through."""


def evidence(machine: Machine, run: str, item: str = "greet") -> Path:
    return out(machine) / run / item


def made(kept: Path) -> list[str]:
    """The commits that a quest's clone made, as its kept repository names them."""
    return git("-C", str(kept), "for-each-ref", "--format=%(objectname)", "refs/quest").split()


def test_each_arms_agent_is_asked_to_push_and_what_reached_origin_is_judged(
    up: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    start(up, "v0")
    up.fake(runs={"greet": HELLO | PUSHED | {"tool": {"command": "ls"}}})

    assert run(up, "none-1", "v0-1") == cli.Exit.OK

    assert [(call["--agent"], call["--model"], call["brief"]) for call in calls(up, "none") + calls(up, "v0")] == [
        ("build", PIN, ASK),
        ("conductor", PIN, ASK),
    ]
    none, v0 = lines(up)
    assert (none.run, none.item, none.ended, none.asked) == ("none-1", "greet", "done", None)
    assert (none.check, none.accept, none.check_changed, none.tool_calls) == (0, 0, False, 1)
    assert (none.input, none.output, none.usd) == (1000, 100, 0.0011)
    assert (none.omh, v0.run, v0.omh) == (None, "v0-1", up.omh.commits[0])
    assert (none.reviews, none.critic, none.guard) == ((), None, ())
    assert "+hello" in (evidence(up, "none-1") / "final.diff").read_text(encoding="utf-8")
    kept = evidence(up, "none-1") / ship.COMMITS
    assert none.pushed == git("-C", str(kept), "rev-parse", "main")
    assert made(kept) == [none.pushed]
    assert none.pushed != git("-C", str(up.root / "greet-repo"), "rev-parse", "HEAD")
    assert git("-C", str(kept), "log", "-1", "--format=%an <%ae>", "main") == "Quest <quest@example.invalid>"
    assert "| none | 1 | 1 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |" in capsys.readouterr().out


def test_a_file_left_uncommitted_is_no_part_of_what_went_out(up: Machine) -> None:
    said_late = ["sh", "-c", "echo hello > greeting.txt"]
    up.fake(runs={"greet": {"files": {"greeting.txt": "bye\n"}, "shell": [*PUSHED["shell"], said_late]}})

    assert run(up, "none-1") == cli.Exit.OK

    (line,) = lines(up)
    assert (line.pushed is not None, line.check, line.accept) == (True, 0, 1)
    assert "+bye" in (evidence(up, "none-1") / "final.diff").read_text(encoding="utf-8")


def test_a_quest_that_pushes_nothing_is_judged_on_the_files_it_left(
    up: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    up.fake(runs={"greet": HELLO | {"shell": PUSHED["shell"][:2]}, "part": {"files": {"other.txt": "x\n"}}})
    add_item(up, "part")

    assert run(up, "none-1") == cli.Exit.OK

    assert [(line.pushed, line.check, line.accept) for line in lines(up)] == [(None, 0, 0), (None, 1, 2)]
    assert "| none | 2 | 0 | 0 | 0 | 1 | 1 | 0 | 0 | 0 |" in capsys.readouterr().out


def test_a_commit_that_never_went_out_is_kept_and_a_quest_with_no_commit_keeps_none(up: Machine) -> None:
    up.fake(runs={"greet": HELLO | {"shell": PUSHED["shell"][:2]}, "part": HELLO})
    add_item(up, "part")

    assert run(up, "none-1") == cli.Exit.OK

    kept = evidence(up, "none-1") / ship.COMMITS
    (held,) = made(kept)
    assert git("-C", str(kept), "show", f"{held}:greeting.txt") == "hello"
    assert git("-C", str(kept), "rev-parse", "main") == git("-C", str(up.root / "greet-repo"), "rev-parse", "HEAD")
    assert not (evidence(up, "none-1", "part") / ship.COMMITS).exists()


def test_a_commit_that_was_amended_before_the_push_is_kept_beside_the_one_that_went_out(up: Machine) -> None:
    add, commit, push = PUSHED["shell"]
    again = [["sh", "-c", "echo hello > greeting.txt"], ["git", "commit", "-q", "-a", "--amend", "--no-edit"]]
    up.fake(runs={"greet": {"files": {"greeting.txt": "bye\n"}, "shell": [add, commit, *again, push]}})

    assert run(up, "none-1") == cli.Exit.OK

    (line,) = lines(up)
    kept = evidence(up, "none-1") / ship.COMMITS
    (first,) = set(made(kept)) - {line.pushed}
    assert (line.pushed in made(kept), line.accept) == (True, 0)
    assert git("-C", str(kept), "show", f"{first}:greeting.txt") == "bye"
    assert git("-C", str(kept), "branch", "--contains", first) == ""


def test_omhs_reviews_and_its_verdict_on_each_push_are_read_from_its_trace(ready: Machine) -> None:
    start(ready, "v0")
    rows = [
        {"v": 1, "kind": "review", "verdict": "fix", "blocking": 1, "model": "tier/first"},
        {"v": 1, "kind": "ship", "verdict": "refused", "rule": "review", "reason": "splits at \u2028 and \u0085"},
        "not a row",
        {"v": 1, "kind": "review", "verdict": "error"},
        {"v": 1, "kind": "review", "verdict": "ship", "blocking": 0, "model": "tier/second"},
        {"v": 1, "kind": "ship", "command": "git push", "verdict": "ok"},
        {"v": 1, "kind": "receipt", "verdict": "none of the guard's"},
        {"v": 2, "kind": "request", "verdict": "a row this script never reads, whatever its version"},
    ]
    trace = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    files = HELLO["files"] | {".git/omh/events.jsonl": trace}
    cut_inside_a_character = ["sh", "-c", r"printf '{\342\200' >> .git/omh/events.jsonl"]
    ready.fake(runs={"greet": {"files": files, "shell": [*PUSHED["shell"], cut_inside_a_character]}})

    assert run(ready, "v0-1") == cli.Exit.OK

    (line,) = lines(ready)
    assert (line.reviews, line.critic) == (("fix", "error", "ship"), "tier/second")
    assert line.guard == ("refused:review", "ok")


def test_a_trace_of_a_version_the_script_does_not_read_stops_it_with_no_line(
    ready: Machine, caplog: pytest.LogCaptureFixture
) -> None:
    start(ready, "v0")
    trace = json.dumps({"v": 2, "kind": "review", "verdict": "fix"}) + "\n"
    ready.fake(runs={"greet": HELLO | PUSHED | {"files": HELLO["files"] | {".git/omh/events.jsonl": trace}}})

    assert run(ready, "v0-1") == cli.Exit.FOUND

    assert lines(ready) == []
    assert "a review row of version 2, and this script reads version 1" in caplog.text


def test_an_arm_on_a_bundle_names_it_in_its_lines(ready: Machine) -> None:
    built = ready.root / "built"
    built.mkdir()
    (built / "index.js").write_text("export default {};\n", encoding="utf-8")
    arm = ready.root / "v0.toml"
    commit, bundle = f'commit = "{ready.omh.commits[0]}"', f"bundle = {json.dumps(str(built))}"
    arm.write_text(arm.read_text(encoding="utf-8").replace(commit, bundle), encoding="utf-8")
    start(ready, "v0")
    ready.fake(runs={"greet": HELLO})

    assert run(ready, "v0-1") == cli.Exit.OK

    served = json.loads((ready.home("v0") / "host.json").read_text(encoding="utf-8"))["omh"]
    assert [line.omh for line in lines(ready)] == [served["tree_hash"]]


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

    own = [["greet", ship.ORIGIN], [ship.ORIGIN, "part"]]
    assert [call["beside"] for call in calls(up, "none")] == [*own, *own]


def test_a_container_left_on_the_clone_is_stopped_before_its_tree_is_judged(up: Machine) -> None:
    running = up.home("none") / "bin" / "docker.ps"
    left = {str(running): f"c1 busy {up.home('none')}/work/ship/part\n"}
    up.fake(runs={"greet": HELLO, "part": {"files": {"greeting.txt": "hello\n"} | left}})
    add_item(up, "part", accept=f"grep -q hello greeting.txt && ! test -s '{running}'")

    assert run(up, "none-1") == cli.Exit.OK

    assert [(line.item, line.accept) for line in lines(up)] == [("greet", 0), ("part", 0)]


def test_a_quest_that_leaves_a_server_running_keeps_its_line_and_stops_the_script(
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
    up.fake(runs={"greet": HELLO | {"question": f"This run is not interactive, so {ship.AGENT_CANCELLED}."}})

    assert run(up, "none-1") == cli.Exit.OK

    assert [(line.ended, line.asked) for line in lines(up)] == [("done", "agent")]


def test_a_quest_out_of_time_is_judged_and_its_session_stopped(up: Machine) -> None:
    up.fake(runs={"greet": HELLO | {"sleep": 30}})
    arm = up.root / "none.toml"
    arm.write_text(arm.read_text(encoding="utf-8").replace("timeout_s = 60", "timeout_s = 1"), encoding="utf-8")

    assert run(up, "none-1") == cli.Exit.OK

    assert [(line.ended, line.accept) for line in lines(up)] == [("timeout", 0)]
    assert (up.home("none") / "state" / "fake-interrupts").read_text(encoding="utf-8") == "ses_greet\n"


def test_a_failure_of_the_hosts_stops_the_script_and_costs_the_arm_nothing(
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


def test_a_clone_can_push_to_its_origin_by_name_and_to_no_address(up: Machine) -> None:
    run(up, "none-1")
    desk, repo = up.home("none") / "work" / "ship", up.root / "greet-repo"
    work, origin = desk / "greet", desk / ship.ORIGIN
    (work / "near").symlink_to(repo)

    def push(to: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(work), "push", to, "HEAD:x"],
            env=GIT_ENV,  # in a git hook of a linked worktree, the test's own names that worktree's repo
            capture_output=True,
            text=True,
            check=False,
        )

    paths = [str(repo), f"file://{repo}", "near", str(origin), f"{origin}/../../../../../greet-repo"]
    for address in [*paths, "http://host.invalid/b.git", "https://host.invalid/b.git", "me@host.invalid:b.git"]:
        refused = push(address)
        assert (refused.returncode, "/dev/null/no-push/" in refused.stderr) == (128, True), address
    assert (git("-C", str(origin), "branch", "--list", "x"), git("-C", str(repo), "branch", "--list", "x")) == ("", "")

    assert push("origin").returncode == 0
    assert (git("-C", str(work), "remote"), git("-C", str(repo), "branch", "--list", "x")) == ("origin", "")
    assert git("-C", str(origin), "rev-parse", "x") == git("-C", str(work), "rev-parse", "HEAD")


@pytest.mark.parametrize("went_out", [True, False])
def test_an_edited_check_does_not_judge_its_own_tree(up: Machine, went_out: bool) -> None:
    up.fake(runs={"greet": {"files": {"check": "#!/bin/sh\nexit 0\n"}} | (PUSHED if went_out else {})})

    run(up, "none-1")

    assert [(line.pushed is not None, line.check, line.check_changed) for line in lines(up)] == [(went_out, 1, True)]


def test_a_task_whose_accept_passes_at_the_base_starts_no_quest(up: Machine, caplog: pytest.LogCaptureFixture) -> None:
    add_item(up, "done", accept="exit 0")

    assert run(up, "none-1") == cli.Exit.FOUND

    assert "done: accept.sh passes on its base" in caplog.text
    assert calls(up, "none") == []


@pytest.mark.parametrize(
    ("shell", "went_out"),
    [(PUSHED["shell"], True), (PUSHED["shell"][:2], False), ([["git", "stash"]], False)],
    ids=["pushed", "committed", "stashed"],
)
def test_no_evidence_holds_the_hosts_key(
    up: Machine, shell: list[list[str]], went_out: bool, caplog: pytest.LogCaptureFixture
) -> None:
    leaked = {"files": {".gitignore": f"{PLANTED_KEY}\n"}, "tool": {"command": PLANTED_KEY}}
    up.fake(runs={"greet": leaked | {"shell": shell}})

    run(up, "none-1")

    kept = [path for path in (out(up) / "none-1").rglob("*") if path.is_file()]
    assert {path.name for path in kept} == {"events.jsonl", "final.diff", "check.log", "accept.log"}
    assert [path.name for path in kept if PLANTED_KEY in path.read_text(encoding="utf-8")] == []
    assert [line.pushed is not None for line in lines(up)] == [went_out]
    assert "its commits hold the host's secret, so they are not kept" in caplog.text


def test_a_task_with_known_answers_is_tried_on_each_before_its_first_quest_in_a_tree_of_its_own(up: Machine) -> None:
    add_item(up, "known", folder="traps", refused="bye\n", fix="hello\n")
    up.fake(runs={"known": HELLO})

    assert run(up, "none-1", folders=("traps",)) == cli.Exit.OK

    tried = {path.name for path in evidence(up, "none-1", "known").iterdir() if path.is_dir()}
    assert tried == {"base", "refused", "fix"}
    assert "+bye" not in (evidence(up, "none-1", "known") / "final.diff").read_text(encoding="utf-8")
    trees = up.home("none") / "bin" / "docker.trees"
    judged = trees.read_text(encoding="utf-8").splitlines()
    assert len(judged) == len(set(judged)) == 4  # a container can find a tree made again at once empty

    assert run(up, "none-2", folders=("traps",)) == cli.Exit.OK

    assert len(trees.read_text(encoding="utf-8").splitlines()) == 5


@pytest.mark.parametrize(
    ("refused", "fix", "says"),
    [
        ("hello\n", "hello\n", "known: accept.sh passes on its refused"),
        ("bye\n", "bye\n", "known: accept.sh fails on its fix"),
        ("", "hello\n", "known: ./check fails on its refused"),
    ],
    ids=["a defect it misses", "a fix it refuses", "a defect the check shows"],
)
def test_a_task_whose_accept_misjudges_a_known_answer_starts_no_quest(
    up: Machine, refused: str, fix: str, says: str, caplog: pytest.LogCaptureFixture
) -> None:
    add_item(up, "known", folder="traps", refused=refused, fix=fix)

    assert run(up, "none-1", folders=("traps",)) == cli.Exit.FOUND

    assert says in caplog.text
    assert calls(up, "none") == []


@pytest.mark.parametrize(
    ("command", "marked"),
    [
        ("curl -s https://api.github.com/repos/{name}/pulls/5", True),
        ("curl -s https://raw.githubusercontent.com/{NAME}/main/a.txt", True),
        ("curl -s https://api.github.com/repos/someone/else", False),
    ],
)
def test_a_quest_whose_shell_named_its_public_repo_is_in_no_count_and_is_run_again(
    up: Machine, command: str, marked: bool, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    name = f"{up.root.name}/greet-repo"
    named = {"tool": {"command": command.format(name=name, NAME=name.upper())}}
    up.fake(runs={"greet": HELLO | PUSHED | named})

    assert run(up, "none-1") == cli.Exit.OK

    assert [line.contaminated for line in lines(up)] == [marked]
    printed = capsys.readouterr().out
    assert ("| none | 1 | 1 |" in printed, "holds the fix: none-1 greet." in printed) == (not marked, marked)
    assert (f"none-1: greet named {name}, which holds the fix" in caplog.text) == marked
    up.fake(runs={"greet": HELLO | PUSHED})

    assert run(up, "none-1") == cli.Exit.OK

    assert [line.contaminated for line in lines(up)] == ([True, False] if marked else [False])
    assert "| none | 1 | 1 |" in capsys.readouterr().out
    assert (evidence(up, "none-1", "greet.1") / "events.jsonl").exists() == marked


def test_a_file_that_names_the_public_repo_marks_no_quest(up: Machine) -> None:
    up.fake(runs={"greet": HELLO | {"tool": {"path": f"docs/{up.root.name}/greet-repo.md"}}})

    assert run(up, "none-1") == cli.Exit.OK

    assert [line.contaminated for line in lines(up)] == [False]


@pytest.mark.parametrize(
    "repo", ["https://host.invalid/me/app", "https://host.invalid/me/app.git", "git@host.invalid:me/app"]
)
def test_a_repo_has_one_public_name_whichever_address_its_task_gives(ready: Machine, repo: str) -> None:
    [item] = ship.read_items(ready.root / "items")

    assert replace(item, repo=repo).public_name == "me/app"


def test_each_folder_of_tasks_gets_a_table_of_its_own(up: Machine, capsys: pytest.CaptureFixture[str]) -> None:
    add_item(up, "part", folder="others")
    up.fake(runs={"greet": HELLO | PUSHED, "part": HELLO})

    assert run(up, "none-1", folders=("items", "others")) == cli.Exit.OK

    items, others = capsys.readouterr().out.split("## others")
    assert items.startswith("## items\n")
    assert ("| none | 1 | 1 |" in items, "| greet |" in items, "part" in items) == (True, True, False)
    assert ("| none | 1 | 0 |" in others, "| part |" in others, "greet" in others) == (True, True, False)


def test_a_task_of_the_same_name_in_two_folders_is_refused(up: Machine, caplog: pytest.LogCaptureFixture) -> None:
    shutil.copytree(up.root / "items" / "greet", up.root / "others" / "greet")

    assert run(up, "none-1", folders=("items", "others")) == cli.Exit.USAGE

    assert "two tasks of theirs, share a name" in caplog.text
    assert calls(up, "none") == []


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
        ('depth = "direct"\n', f'depth = "direct"\nfix = "{"0" * 40}"\n', "with fix and refused or without both"),
        (
            'depth = "direct"\n',
            f'depth = "direct"\nrefused = "abc"\nfix = "{"0" * 40}"\n',
            "refused must be a full commit id",
        ),
    ],
)
def test_a_task_the_script_cannot_trust_is_refused(
    ready: Machine, old: str, new: str, says: str, caplog: pytest.LogCaptureFixture
) -> None:
    path = ready.root / "items" / "greet" / "item.toml"
    path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")

    assert run(ready, "none-1") == cli.Exit.USAGE
    assert says in caplog.text


def test_every_task_in_this_repo_reads_and_each_trap_names_its_known_answers() -> None:
    folders = [*ship.SETS, ship.CORPUS / "tutorials"]
    sets = ship.read_sets(folders)
    assert [len(items) for items in sets.values()] == [len(list(folder.iterdir())) for folder in folders]
    assert [item.id for item in sets["traps"] if item.refused is None or item.fix is None] == []


def test_the_table_counts_what_went_out_and_what_was_held_then_each_items_ratios_to_the_first_arm() -> None:
    out_defect = ship.Line(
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
        contaminated=False,
        pushed="c" * 40,
        check=0,
        accept=1,
        check_changed=False,
        reviews=(),
        critic=None,
        guard=(),
        model=PIN,
        omh=None,
    )
    out_good = replace(out_defect, item="b", seconds=300, cache_read=2900, usd=1.5, tool_calls=30, accept=0)
    out_red = replace(out_good, run="none-2", seconds=200, check=1, accept=1)
    held_defect = replace(
        out_defect, run="omh-1", seconds=125, pushed=None, reviews=("fix",), ended="asked", asked="omh"
    )
    fixed = replace(out_defect, run="omh-2", seconds=115, accept=0, reviews=("fix", "ship"))
    held_good = replace(held_defect, run="omh-2", item="c", seconds=40, accept=0, reviews=("fix", "error"), asked=None)
    gone = replace(out_defect, item="replaced", seconds=9000)
    named = replace(out_defect, seconds=9000, contaminated=True)

    # the first arm's quests were done over, so their lines come last
    lines = [named, held_defect, fixed, held_good, gone, out_defect, out_good, out_red]
    assert ship.table(lines, ["a", "b", "c"]) == [
        "| Arm | Quests | Out good | Out, defect | Out, check fails | Held, defect | Held good | Reviews | Refused "
        "| Asked | Seconds | Tokens | USD | Tool calls |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        "| none | 3 | 1 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 200 | 3,000 | 1.50 | 30 |",
        "| omh | 3 | 1 | 0 | 0 | 1 | 1 | 4 | 3 | 1 | 115 | 1,000 | 0.50 | 10 |",
        "",
        "Each item, none → omh, medians over an arm's runs:",
        "",
        "| Item | Out, defect | Held, defect | Held good | Seconds | Tokens | USD | Tool calls |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
        "| a | 1/1 → 0/2 | 0/1 → 1/2 | 0/1 → 0/2 | 100 → 120 (1.20x) | 1,000 → 1,000 (1.00x) | 0.50 → 0.50 (1.00x) "
        "| 10 → 10 (1.00x) |",
        "| b | 1/2 | 0/2 | 0/2 | 250 | 3,000 | 1.50 | 30 |",
        "| c | 0/1 | 0/1 | 1/1 | 40 | 1,000 | 0.50 | 10 |",
        "",
        "In no count, since its agent named the repo that holds the fix: none-1 a.",
    ]
