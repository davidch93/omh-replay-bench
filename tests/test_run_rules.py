"""`domain.run`: an item's stream tallies into its record, priced at list price with reasoning as output; its ending
decides its outcome; and a resume names every fact of the run's configuration that moved, and only those."""

import dataclasses
from datetime import date
from pathlib import PurePath

import pytest

from replay_bench.domain import fieldpaths, parse, run
from replay_bench.domain.model import Event, Finding, OmhCommit, Price, RunFacts, RunManifest, ToolCall, Usage

from support import Load

FACTS = RunFacts(
    arm="/arms/shipped.toml",
    arm_sha256="a" * 64,
    role="reviewer",
    brief="blind",
    host="shipped",
    opencode="2.5.1",
    omh=OmhCommit(commit="1" * 40),
    config_sha256="c" * 64,
    agent="reviewer",
    model="provider-a/model-b#high",
    system_sha256="d" * 64,
    tool_commit=None,
    started=date(2026, 11, 29),
)
FINDINGS = (Finding(id="F1", statement="A defect.", where=("a.py:1",)),)


def test_list_cost_prices_reasoning_as_output() -> None:
    usage = Usage(input=1_000_000, output=1_000_000, reasoning=1_000_000, cache_read=1_000_000, cache_write=1_000_000)

    assert run.list_cost(usage, Price(input=2, output=10, cache_read=0.2, cache_write=2)) == pytest.approx(24.2)


def test_a_stream_tallies_its_steps_reply_errors_and_each_leak_once_whatever_its_case(document: Load) -> None:
    searched = ("/srv/field", "corpora")
    tree = fieldpaths.tree(parse.parse_item(document("item.first-set.json"), PurePath("item.json")), [], [])
    events = [
        Event(type="step_start", session="ses_1"),
        Event(
            type="tool_use",
            session="ses_1",
            tool=ToolCall(input='{"filePath": "/data/x/corpora"}', reads="/data/x/corpora", output=""),
        ),
        Event(type="step_finish", session="ses_1", step=Usage(booked_usd=0.5, input=10, output=2)),
        Event(
            type="tool_use",
            session="ses_1",
            tool=ToolCall(input='{"command": "cat /SRV/FIELD/y"}', reads="cat /SRV/FIELD/y", output="/data/x/corpora"),
        ),
        Event(type="text", session="ses_1", text="first"),
        Event(type="step_finish", session="ses_1", step=Usage(booked_usd=0.25, input=5, reasoning=1)),
        Event(type="error", session="ses_1", error="ECONNRESET"),
        Event(type="text", session="ses_1", text="last"),
    ]
    tally = run.Tally()
    for event in events:
        tally = run.tally(tally, event, searched, tree)

    assert tally == run.Tally(
        session="ses_1",
        steps=2,
        usage=Usage(booked_usd=0.75, input=15, output=2, reasoning=1),
        reply="last",
        errors=("ECONNRESET",),
        leaks=("corpora", "/srv/field"),
    )


@pytest.mark.parametrize(
    ("ending", "returncode", "errors", "findings", "outcome"),
    [
        ("exited", 0, (), FINDINGS, "ok"),
        ("exited", 0, (), None, "unparsed"),
        ("exited", 1, (), FINDINGS, "infra"),
        ("exited", 0, ("ECONNREFUSED",), FINDINGS, "infra"),
        ("timeout", None, (), None, "timeout"),
        ("stopped", None, ("ECONNRESET",), None, "aborted"),
    ],
    ids=["ok", "unparsed", "exit-1", "error-event", "timeout", "stopped"],
)
def test_an_items_ending_decides_its_outcome(
    ending: run.Ending,
    returncode: int | None,
    errors: tuple[str, ...],
    findings: tuple[Finding, ...] | None,
    outcome: str,
) -> None:
    assert run.outcome_of(ending, returncode, run.Tally(errors=errors), findings) == outcome


def test_a_role_that_reached_its_items_own_field_tree_ends_contaminated_whatever_it_replied() -> None:
    assert run.outcome_of("exited", 0, run.Tally(reached="/srv/field/widgets"), FINDINGS) == "contaminated"


def test_a_resume_names_each_fact_that_moved() -> None:
    now = dataclasses.replace(FACTS, model="provider-a/model-c", system_sha256="e" * 64, omh=OmhCommit(commit="2" * 40))

    problems = run.resume_problems(FACTS, 50, now, 40, run="r1")

    assert [problem.detail for problem in problems] == [
        f"OMH: ran commit {'1' * 12}, now commit {'2' * 12}",
        "model: ran provider-a/model-b#high, now provider-a/model-c",
        f"system prompt: ran {'d' * 12}, now {'e' * 12}",
        "step bound: ran 50, now 40",
    ]


def test_runs_under_two_claude_code_versions_are_neither_resumed_nor_pooled_as_one() -> None:
    ran = dataclasses.replace(FACTS, claude="2.1.326")
    now = dataclasses.replace(FACTS, claude="2.1.347")
    manifests = [(each, RunManifest(sets=(), facts=facts)) for each, facts in (("r1", ran), ("r2", now))]

    assert [problem.detail for problem in run.resume_problems(ran, None, now, None, run="r1")] == [
        "Claude Code: ran 2.1.326, now 2.1.347"
    ]
    assert [problem.detail for problem in run.pooled_problems(manifests)] == [
        "Claude Code: 2.1.347, where run r1 ran 2.1.326"
    ]


def test_a_resume_under_another_arm_file_on_the_same_configuration_has_no_problem() -> None:
    now = dataclasses.replace(
        FACTS, arm="/arms/raised-budget.toml", arm_sha256="f" * 64, host="other", tool_commit="1" * 40
    )

    assert run.resume_problems(FACTS, 50, now, 50, run="r1") == []
