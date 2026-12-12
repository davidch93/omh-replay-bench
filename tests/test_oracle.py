"""The oracle: its brief is the one its field quest sent, after the host's preface and with field paths pointed at the
replay checkout; its verdict reads into a ruling, and a refutation into one finding; and an oracle arm runs, matches
and scores through `bench`, an item with no recorded brief ending `not-run`. Run against the fake CLIs in
`tests/fake_opencode.py` and `tests/fake_claude.py`, on a machine of the test's own."""

import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path, PurePath
from typing import Any

import pytest

from replay_bench import cli, config
from replay_bench.adapters import proc
from replay_bench.domain import model, parse
from replay_bench.roles import oracle

from support import ARM, Kit, Load, Machine, bench, edit_json, fakes, install_claude, write_json

PREFACE = "You are a subagent spawned by another session.\n"
"""What the field host puts before every dispatched brief, and what a recorded brief lacks."""
CHECKOUT = PurePath("/hosts/oracle/work/r1/widgets-12")
ROOT = PurePath("/srv/field/workspace")
FIELD = f"{ROOT}/widgets"
"""The item's own field checkout, under the one field root."""
REFUSED = (str(ROOT), "/data", config.CORPORA)

ASSERTION = "parse() keeps a last line with no newline."
REASON = "parse.py:41 strips the last line before splitting."

ORACLE_ARM = (
    ARM.replace('name = "example"', 'name = "oracle"')
    .replace('role = "reviewer"', 'role = "oracle"')
    .replace('brief = "briefed"', 'brief = "recorded"')
)
KEYS = ("widgets-1", "widgets-2", "widgets-3", "widgets-4", "widgets-5")
UNBRIEFED = "widgets-5"
"""The item whose field quests never dispatched the oracle."""
STOP_WITHIN_S = 10.0


def verdict(satisfied: object, **fields: object) -> str:
    """A reply ending in a verdict in the oracle's return contract."""
    body = {"satisfied": satisfied, "assertion": ASSERTION, "reason": REASON, "outOfRemit": []} | fields
    return f"I read parse.py.\n\n```json\n{json.dumps(body, indent=2)}\n```"


def render(document: Load, recorded: str) -> str:
    item = parse.parse_item(document("item.first-set.json"), PurePath("item.json"))
    return oracle.render(
        item, "recorded", CHECKOUT, synced=False, roots=[ROOT], temp_dirs=[], refused=REFUSED, recorded=recorded
    )


def test_the_brief_is_the_recorded_one_after_the_hosts_preface_with_its_field_paths_at_the_checkout(
    document: Load,
) -> None:
    directory = document("item.first-set.json")["directory"]
    recorded = (
        f"Judge {FIELD}/widgets/parse.py, its worktree's {FIELD}-fix-crlf/README.md and {directory}/tests.\n"
        "1. Ünïcode stays as written.\n"
    )

    assert render(document, recorded) == (
        f"{PREFACE}Judge {CHECKOUT}/widgets/parse.py, its worktree's {CHECKOUT}/README.md and {CHECKOUT}/tests.\n"
        "1. Ünïcode stays as written.\n"
    )


@pytest.mark.parametrize(
    "named",
    [f"{ROOT}/other-repo/x.py", f"/mnt/backup/{config.CORPORA}/sets/first", "/data/runs/gpt-1"],
    ids=["another-repo", "corpora", "data-root"],
)
def test_a_recorded_brief_that_would_still_name_a_refused_path_is_refused(document: Load, named: str) -> None:
    with pytest.raises(oracle.BriefError, match="its recorded brief would name"):
        render(document, f"Compare {named}.")


@pytest.mark.parametrize(
    ("satisfied", "findings", "ruling"),
    [
        (True, (), "satisfied"),
        (False, (model.Finding(id="F1", statement=f"{ASSERTION}\n{REASON}", where=()),), "refuted"),
        ("unchecked", (), "unchecked"),
    ],
    ids=["true", "false", "unchecked"],
)
def test_a_verdict_reads_into_its_ruling_and_a_refutation_into_one_finding(
    satisfied: object, findings: tuple[model.Finding, ...], ruling: model.Ruling
) -> None:
    reply = verdict(satisfied)

    assert (oracle.parse(reply), oracle.ruling(reply)) == (findings, ruling)


def test_the_last_fenced_json_block_is_the_verdict() -> None:
    reply = f"{verdict(False)}\n\nOn a second read:\n\n{verdict(True)}"

    assert (oracle.parse(reply), oracle.ruling(reply)) == ((), "satisfied")


def test_a_refutations_assertions_given_as_a_list_read_one_a_line() -> None:
    reply = verdict(False, assertion=["A keeps the last line.", "B keeps CRLF."], reason="B splits on LF only.")

    statement = "A keeps the last line.\nB keeps CRLF.\nB splits on LF only."
    assert oracle.parse(reply) == (model.Finding(id="F1", statement=statement, where=()),)


@pytest.mark.parametrize(
    "reply",
    [
        f"```\n{json.dumps({'satisfied': False})}\n```",
        f"No fence: {json.dumps({'satisfied': False})}",
        '```json\n{"satisfied": false, "assertion": "README.md shows ```sh blocks."}\n```',
    ],
    ids=["untagged-fence", "no-fence", "fence-run-in-a-string"],
)
def test_a_verdict_is_read_wherever_omhs_own_reader_finds_one(reply: str) -> None:
    assert oracle.ruling(reply) == "refuted"


@pytest.mark.parametrize(
    "reply",
    [
        "I could not rule.",
        '```json\n[{"satisfied": false}]\n```',
        f"{verdict(True)}\n```json\n[]\n```",
        f"{verdict(True)}\nI hope this helps.",
        f"{verdict(False)}\n\nOn a second read:\n\n```json\n" + '{"satisfied": tr',
        f"{json.dumps({'satisfied': False})}\n```",
        '```json\n{"satisfied": false,}\n```',
        verdict("true"),
        verdict(1),
        verdict(None),
        '```json\n{"assertion": "A holds."}\n```',
    ],
    ids=[
        "no-block",
        "list",
        "list-last",
        "prose-after",
        "cut-after-a-draft",
        "closed-never-opened",
        "invalid",
        "string-true",
        "one",
        "null",
        "no-satisfied",
    ],
)
def test_a_reply_that_ends_in_no_verdict_holds_no_findings_and_no_ruling(reply: str) -> None:
    assert (oracle.parse(reply), oracle.ruling(reply)) == (None, None)


def brief(machine: Machine, key: str) -> str:
    """Item `key`'s recorded brief, its lines ending in CRLF as a field brief's may: they reach the role as recorded."""
    return f"Judge {key} in {machine.field_root}/widgets/a.txt against these criteria:\r\n1. a.txt reads head.\r\n"


def briefs_dir(machine: Machine) -> Path:
    return machine.root / "data" / "briefs" / "oracle" / "first"


@pytest.fixture
def host(machine: Machine, kit: Kit) -> Iterator[Path]:
    """A host up for an oracle arm, whose path it gives, and set `first` of five items labelled D1 each, with each
    item's recorded brief but the last's, whose quests never dispatched the oracle. The fake replies to the first four
    with a refutation, a pass, an `unchecked` and no verdict."""
    for key in KEYS:
        kit.item(key, [kit.defect("D1")])
    assert bench("sets", "import", "verifier-replay", kit.path, "first") == cli.Exit.OK
    briefed = [key for key in KEYS if key != UNBRIEFED]
    for key in briefed:
        path = briefs_dir(machine) / f"{key}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(brief(machine, key), encoding="utf-8", newline="")
    sources = [
        {"key": key, "quest": "ses_quest1", "dispatch": f"ses_{key}", "called_ms": 1, "store_sha256": "0" * 64}
        for key in briefed
    ]
    record = {"schema_version": 1, "searched": ["0" * 64], "briefs": sources, "no_dispatch": [UNBRIEFED]}
    write_json(briefs_dir(machine) / "briefs.json", record)
    arm = machine.root / "oracle.toml"
    arm.write_text(ORACLE_ARM, encoding="utf-8")
    assert bench("host", "up", arm) == cli.Exit.OK
    replies = [verdict(False), verdict(True), verdict("unchecked"), "I ran out of steps before ruling."]
    machine.fake(runs={key: {"reply": reply} for key, reply in zip(briefed, replies, strict=True)})
    yield arm
    for pid in fakes(machine.root):
        proc.stop(pid, grace_s=STOP_WITHIN_S)


def run(arm: Path, *argv: str) -> int:
    return bench("run", arm, "r1", "--set", "first", *argv)


def findings(machine: Machine, key: str) -> dict[str, Any]:
    return json.loads((machine.root / "data" / "runs" / "r1" / f"{key}.findings.json").read_text(encoding="utf-8"))


def ran(machine: Machine) -> list[dict[str, Any]]:
    """Each `run` the oracle host's fake was called for, in order."""
    path = machine.home("oracle") / "state" / "fake-runs.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def ran_keys(machine: Machine) -> list[str]:
    """The item keys the oracle host's fake ran, in order."""
    return [call["argv"][call["argv"].index("--title") + 1].rsplit("/", 1)[1] for call in ran(machine)]


def test_an_oracle_run_keeps_each_items_ruling_and_a_refutation_as_its_one_finding(
    machine: Machine, host: Path
) -> None:
    assert run(host) == cli.Exit.OK

    recorded = {key: findings(machine, key) for key in KEYS}
    assert {key: (found["outcome"], found.get("ruling"), found.get("findings")) for key, found in recorded.items()} == {
        "widgets-1": ("ok", "refuted", [{"id": "F1", "statement": f"{ASSERTION}\n{REASON}", "where": []}]),
        "widgets-2": ("ok", "satisfied", []),
        "widgets-3": ("ok", "unchecked", []),
        "widgets-4": ("unparsed", None, None),
        "widgets-5": ("not-run", None, None),
    }


def test_an_item_whose_role_exited_non_zero_keeps_no_ruling_though_its_reply_ends_in_one(
    machine: Machine, host: Path
) -> None:
    machine.fake(runs={"widgets-1": {"reply": verdict(False), "exit": 1}})

    assert run(host) == cli.Exit.FOUND
    recorded = findings(machine, "widgets-1")
    assert (recorded["outcome"], "ruling" in recorded) == ("infra", False)


def test_each_item_is_briefed_with_its_recorded_brief_and_run_as_the_oracle(machine: Machine, host: Path) -> None:
    assert run(host) == cli.Exit.OK

    checkout = machine.home("oracle") / "work" / "r1" / "widgets-1"
    prompt = (machine.root / "data" / "runs" / "r1" / "widgets-1.prompt.md").read_text(encoding="utf-8", newline="")
    assert prompt == PREFACE + brief(machine, "widgets-1").replace(f"{machine.field_root}/widgets", str(checkout))
    argv = ran(machine)[0]["argv"]
    assert (argv[argv.index("--agent") + 1], argv[-1]) == ("oracle", prompt)


def test_an_item_with_no_recorded_brief_ends_not_run_unstarted_and_is_not_owed(
    machine: Machine, host: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(host) == cli.Exit.OK

    out = capsys.readouterr().out
    assert "4 of 5 items to run, 1 with no recorded brief, which end not-run;" in out
    assert f"  {UNBRIEFED}: not-run: no recorded brief" in out
    assert "owed" not in out
    assert UNBRIEFED not in ran_keys(machine)


def test_a_resume_runs_again_only_the_items_that_did_not_end_scored(machine: Machine, host: Path) -> None:
    machine.fake(runs={"widgets-1": {"reply": verdict(False), "exit": 1}})
    assert run(host) == cli.Exit.FOUND
    machine.fake(runs={"widgets-1": {"reply": verdict(False)}})

    assert run(host) == cli.Exit.OK
    assert ran_keys(machine) == [*KEYS[:4], "widgets-1"]


def test_resuming_once_a_kept_items_recorded_brief_changed_is_refused_and_starts_nothing(
    machine: Machine, host: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.fake(runs={"widgets-1": {"reply": verdict(False), "exit": 1}})
    assert run(host) == cli.Exit.FOUND
    (briefs_dir(machine) / "widgets-2.md").write_text("Judge widgets-2 against another criterion.\n", "utf-8")

    assert run(host) == cli.Exit.REFUSED
    assert ran_keys(machine) == list(KEYS[:4])
    assert "widgets-2: brief-differs" in capsys.readouterr().out


def test_a_pilot_projects_the_full_runs_cost_over_the_items_that_can_run(
    machine: Machine, host: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.fake(runs={"widgets-1": {"steps": [{"cost": 0, "tokens": {"input": 250_000, "output": 0}}]}})

    assert run(host, "--pilot", "1") == cli.Exit.OK
    assert "the full run projects to $1.00 at list price, from 1 items" in capsys.readouterr().out


def test_an_oracle_runs_rulings_and_its_refutations_hit_reach_its_score(
    machine: Machine, host: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install_claude(tmp_path / "fake-claude")
    monkeypatch.setenv("PATH", f"{tmp_path / 'fake-claude'}{os.pathsep}{os.environ['PATH']}")
    assert run(host) == cli.Exit.OK

    assert bench("match", "prep", "m", "--runs", "r1") == cli.Exit.OK
    assert bench("match", "grade", "m", "--model", "fake", "--budget", "5") == cli.Exit.OK
    assert bench("match", "apply", "m") == cli.Exit.OK
    capsys.readouterr()
    assert bench("score", "r1", "--round", "m") == cli.Exit.OK

    printed = capsys.readouterr().out.splitlines()
    assert "  rulings: satisfied 1 (widgets-2); refuted 1 (widgets-1); unchecked 1 (widgets-3)" in printed
    assert "  outcomes: ok 3; unparsed 1 (widgets-4); not-run 1 (widgets-5)" in printed
    assert next(line for line in printed if line.startswith("  strict")).startswith("  strict = lenient: hit 1/4 ")


def test_a_recorded_brief_that_would_name_another_field_repo_stops_the_run_before_any_item(
    machine: Machine, host: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (briefs_dir(machine) / "widgets-2.md").write_text(f"Compare {machine.field_root}/other-repo/a.py.\n", "utf-8")

    assert run(host) == cli.Exit.FOUND
    assert ran(machine) == []
    assert "widgets-2: brief-unrenderable" in capsys.readouterr().out


@pytest.fixture
def temp(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> Path:
    """This machine's temp directory, as `TMPDIR` names it to `bench`: the field's host would have used it too."""
    path = machine.root / "tmp"
    monkeypatch.setenv("TMPDIR", str(path))
    return path


def checkout_of(machine: Machine, key: str) -> Path:
    return machine.home("oracle") / "work" / "r1" / key


def sent(machine: Machine, key: str) -> str:
    """The brief item `key` was sent, as its run keeps it."""
    return (machine.root / "data" / "runs" / "r1" / f"{key}.prompt.md").read_text(encoding="utf-8", newline="")


@pytest.mark.parametrize(
    ("named", "unserved"),
    [
        pytest.param("{checkout}-old/a.txt", "{checkout}-old", id="the-checkout-run-on"),
        pytest.param(
            "{field}/widgets/.worktrees/7-crlf/a.txt", "{checkout}/.worktrees", id="outside-the-reviewed-tree"
        ),
        pytest.param(
            "{temp}/opencode/7-crlf/.worktrees/a.txt",
            "{checkout}/.worktrees",
            id="an-opencode-worktrees-outside-the-reviewed-tree",
        ),
        *(
            pytest.param(f"{other}/opencode/7-crlf/a.txt", f"{other}/opencode/7-crlf", id=f"opencode-under-{name}")
            for name, other in [
                ("macos-temp", "/var/folders/zz/other/T"),
                ("macos-temp-resolved", "/private/var/folders/zz/other/T"),
                ("tmp", "/tmp"),
                ("var-tmp", "/var/tmp"),
            ]
        ),
    ],
)
def test_a_recorded_brief_naming_a_tree_the_checkout_does_not_hold_stops_the_run_before_any_item(
    machine: Machine, host: Path, temp: Path, capsys: pytest.CaptureFixture[str], named: str, unserved: str
) -> None:
    paths = {"checkout": checkout_of(machine, "widgets-2"), "field": machine.field_root, "temp": temp}
    (briefs_dir(machine) / "widgets-2.md").write_text(f"Judge {named.format(**paths)}.\n", "utf-8")

    assert run(host) == cli.Exit.FOUND
    assert ran(machine) == []
    assert f"widgets-2: brief-unserved: its brief would name {unserved.format(**paths)}," in capsys.readouterr().out


def test_a_recorded_brief_naming_an_opencode_worktree_under_the_temp_directory_is_sent_naming_the_checkout(
    machine: Machine, host: Path, temp: Path
) -> None:
    (briefs_dir(machine) / "widgets-2.md").write_text(f"Judge {temp}/opencode/7-crlf/a.txt.\n", "utf-8")

    assert run(host) == cli.Exit.OK
    assert sent(machine, "widgets-2") == f"{PREFACE}Judge {checkout_of(machine, 'widgets-2')}/a.txt.\n"


def test_a_recorded_brief_naming_directories_outside_the_checkout_but_no_worktree_is_sent_as_recorded(
    machine: Machine, host: Path, temp: Path
) -> None:
    recorded = (
        f"Compare a.txt with {temp}/scratch/a.txt, /var/folders/zz/other/T/scratch/a.txt and"
        f" /mnt/backup/tmp/opencode/7-crlf/a.txt; {temp}/opencode and /tmp/opencode hold no worktree of it.\n"
    )
    (briefs_dir(machine) / "widgets-2.md").write_text(recorded, "utf-8")

    assert run(host) == cli.Exit.OK
    assert sent(machine, "widgets-2") == PREFACE + recorded


def never_imported(directory: Path) -> None:
    for path in directory.iterdir():
        path.unlink()


def omitting_widgets_4(directory: Path) -> None:
    edit_json(directory / "briefs.json", lambda record: record["briefs"].pop(3))


@pytest.mark.parametrize(
    ("change", "named"),
    [
        (never_imported, "first: briefs.json: briefs-missing"),
        (omitting_widgets_4, "first: widgets-4: brief-unrecorded"),
    ],
    ids=["never-imported", "item-omitted"],
)
def test_a_set_whose_briefs_do_not_cover_every_item_stops_the_run_before_any_item(
    machine: Machine, host: Path, capsys: pytest.CaptureFixture[str], change: Callable[[Path], None], named: str
) -> None:
    change(briefs_dir(machine))

    assert run(host) == cli.Exit.FOUND
    assert ran(machine) == []
    assert named in capsys.readouterr().out
