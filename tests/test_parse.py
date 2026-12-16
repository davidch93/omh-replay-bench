"""`domain.parse`: every file shape builds its typed value, and a file that does not fit is refused naming its field.

The item, labels and findings fixtures carry keys the engine does not read, as the real files do; they parse.
"""

import tomllib
from collections.abc import Callable
from datetime import date
from pathlib import PurePath
from typing import Any

import pytest

from replay_bench.domain import model, parse

type Load = Callable[[str], dict[str, Any]]
type Mutate = Callable[[dict[str, Any]], object]

PATH = PurePath("doc.json")
OID = {char: char * 40 for char in "acdef1"}

DOCUMENTS: dict[str, Callable[[object, PurePath], object]] = {
    "item.first-set.json": parse.parse_item,
    "item.second-set.json": parse.parse_item,
    "labels.json": parse.parse_labels,
    "findings.json": parse.parse_findings,
    "findings.raw.json": parse.parse_findings,
    "match.json": parse.parse_match,
    "bundle.json": parse.parse_bundle,
    "verdict.json": parse.parse_verdict,
}


def test_the_first_sets_item_parses_with_its_own_fields(document: Load) -> None:
    assert parse.parse_item(document("item.first-set.json"), PATH) == model.Item(
        key="widgets-12",
        repo="example/widgets",
        head_ref="fix/trailing-lines",
        base_ref="main",
        pre_review_head=OID["c"],
        fetch_base=OID["a"],
        pr_body="Keeps the last line when the input has no trailing newline.",
        quests=(
            model.Quest(
                id="ses_quest1",
                ask="Make parse() keep a last line with no newline.",
                model="example-provider/model-a",
            ),
        ),
        issues=(
            model.Issue(
                number=7,
                title="parse() drops the last line",
                body_at_quest_start="Input without a trailing newline loses a line.",
                created="2026-01-01T09:00:00Z",
            ),
        ),
        commits=(
            model.ItemCommit(oid=OID["c"], side="pre", headline="fix: keep the last line", body=""),
            model.ItemCommit(
                oid=OID["d"],
                side="post",
                merge=False,
                headline="fix: keep a last line of whitespace",
                body="The first fix stripped it.",
            ),
        ),
        directory="/srv/checkouts/widgets",
        after_commits=(OID["d"],),
    )


def test_the_second_sets_item_parses_with_its_own_fields(document: Load) -> None:
    item = parse.parse_item(document("item.second-set.json"), PATH)

    assert (item.directory, item.after_commits) == (None, None)
    assert item.quest_start_ms == 1770710400000
    assert item.note == "The opening quest only; issues as they stood at its start."
    assert item.quests[0].later_user_messages == ("Also document it in the README.",)
    assert [commit.side for commit in item.commits] == ["pre", "post"]


def test_labels_parse(document: Load) -> None:
    labels = parse.parse_labels(document("labels.json"), PATH)

    assert labels.commits == (
        model.LabelledCommit(
            oid=OID["d"], source="maintainer", kind="defect-fix", note="Keeps a last line that is only whitespace."
        ),
    )
    assert labels.defects[1] == model.Defect(
        id="D2",
        statement="The PR body says every line is kept; a whitespace-only last line is not.",
        where=("PR body",),
        class_="false-claim",
        severity="low",
        detectable_from="runtime",
        origin="introduced",
        fixed_by=(OID["d"][:12],),
        evidence="The fix makes the claim true.",
        ambiguous=True,
        ambiguity="The claim may only mean non-empty lines.",
    )
    assert labels.no_defect_reason is None


def test_findings_of_an_ok_item_parse(document: Load) -> None:
    findings = parse.parse_findings(document("findings.json"), PATH)

    assert findings.outcome == "ok"
    assert findings.findings is not None
    assert findings.findings[0] == model.Finding(
        id="F1",
        statement="strip() also drops a last line of spaces.",
        where=("widgets/parse.py:41",),
        severity="medium",
    )
    assert (findings.cost_usd, findings.tokens_in, findings.tokens_out, findings.steps, findings.seconds) == (
        0.42,
        51200,
        3100,
        18,
        240.0,
    )


def test_findings_of_an_unparsed_item_keep_its_raw_reply(document: Load) -> None:
    findings = parse.parse_findings(document("findings.raw.json"), PATH)

    assert (findings.outcome, findings.findings) == ("unparsed", None)
    assert findings.raw == "I read parse.py and found nothing that drops a line."
    assert findings.leak_paths == ("read: a path under a field root",)


def test_an_unscored_outcome_parses_without_findings(document: Load) -> None:
    raw = document("findings.raw.json") | {"outcome": "timeout"}

    assert parse.parse_findings(raw, PATH).outcome == "timeout"


def test_a_match_parses(document: Load) -> None:
    assert parse.parse_match(document("match.json"), PATH) == model.Match(
        defects=(
            model.GradedDefect(id="D1", verdict="hit", findings=("F1",), note="Same failure, same line."),
            model.GradedDefect(id="D2", verdict="miss", findings=(), note=""),
        ),
        extra=(
            model.Extra(finding="F2", note="CRLF input is untested.", assessment="likely-real", why="A real gap."),
            model.Extra(finding="F3", note="README drift.", assessment="doubtful", why="The example still runs."),
        ),
    )


def test_a_bundle_parses_with_a_findings_side_and_a_raw_side(document: Load) -> None:
    bundle = parse.parse_bundle(document("bundle.json"), PATH)

    assert [defect.class_ for defect in bundle.defects] == ["behaviour", "false-claim"]
    x, y = bundle.sides
    assert (x.side, [finding.id for finding in x.findings or ()]) == ("X", ["F1", "F2", "F3"])
    assert (y.side, y.findings, y.raw) == ("Y", None, "parse() may lose trailing whitespace lines.")


def test_a_verdict_parses_side_by_side(document: Load) -> None:
    verdict = parse.parse_verdict(document("verdict.json"), PATH)

    assert [side.side for side in verdict.sides] == ["X", "Y"]
    assert verdict.sides[1].match.defects[0] == model.GradedDefect(
        id="D1", verdict="partial", findings=(), note="Names the place, hedged."
    )


def plant(at: list[str | int], value: object) -> Mutate:
    """Set the value at a key path, creating the last key if it is missing."""

    def mutate(doc: dict[str, Any]) -> None:
        target: Any = doc
        for step in at[:-1]:
            target = target[step]
        target[at[-1]] = value

    return mutate


def drop(at: list[str | int]) -> Mutate:
    def mutate(doc: dict[str, Any]) -> None:
        target: Any = doc
        for step in at[:-1]:
            target = target[step]
        del target[at[-1]]

    return mutate


CLOSED_SETS = {
    "defect class": ("labels.json", ["defects", 0, "class"], "style", "defects[0].class"),
    "severity": ("labels.json", ["defects", 0, "severity"], "critical", "defects[0].severity"),
    "detectable_from": ("labels.json", ["defects", 0, "detectable_from"], "docs", "defects[0].detectable_from"),
    "origin": ("labels.json", ["defects", 0, "origin"], "inherited", "defects[0].origin"),
    "commit source": ("labels.json", ["commits", 0, "source"], "bot", "commits[0].source"),
    "commit kind": ("labels.json", ["commits", 0, "kind"], "fix", "commits[0].kind"),
    "commit side": ("item.first-set.json", ["commits", 0, "side"], "middle", "commits[0].side"),
    "finding severity": ("findings.json", ["findings", 0, "severity"], "urgent", "findings[0].severity"),
    "outcome": ("findings.json", ["outcome"], "crashed", "outcome"),
    "grade": ("match.json", ["defects", 0, "verdict"], "maybe", "defects[0].verdict"),
    "assessment": ("match.json", ["extra", 0, "assessment"], "real", "extra[0].assessment"),
}


@pytest.mark.parametrize(("name", "at", "value", "field"), CLOSED_SETS.values(), ids=CLOSED_SETS.keys())
def test_a_value_outside_its_closed_set_is_refused_naming_the_field(
    document: Load, name: str, at: list[str | int], value: str, field: str
) -> None:
    doc = document(name)
    plant(at, value)(doc)

    with pytest.raises(parse.FormatError) as refused:
        DOCUMENTS[name](doc, PATH)

    assert refused.value.field == field
    assert repr(value) in str(refused.value)


SHAPES = {
    "missing field": ("item.first-set.json", drop(["pre_review_head"]), "pre_review_head", "is required"),
    "missing nested field": ("item.second-set.json", drop(["fetch", "base"]), "fetch.base", "is required"),
    "empty id": ("labels.json", plant(["defects", 1, "id"], ""), "defects[1].id", "must not be empty"),
    "string for a list": ("labels.json", plant(["defects", 1, "where"], "x"), "defects[1].where", "list of strings"),
    "boolean for an integer": ("findings.json", plant(["steps"], True), "steps", "must be an integer"),
    "string for a number": ("findings.json", plant(["cost_usd"], "free"), "cost_usd", "must be a finite number"),
    "number in a list of ids": (
        "match.json",
        plant(["defects", 0, "findings"], [1]),
        "defects[0].findings[0]",
        "string",
    ),
    "object for a list": ("item.first-set.json", plant(["quests"], {}), "quests", "must be a list"),
}


@pytest.mark.parametrize(("name", "mutate", "field", "reason"), SHAPES.values(), ids=SHAPES.keys())
def test_a_missing_or_mistyped_field_is_refused_naming_it(
    document: Load, name: str, mutate: Mutate, field: str, reason: str
) -> None:
    doc = document(name)
    mutate(doc)

    with pytest.raises(parse.FormatError) as refused:
        DOCUMENTS[name](doc, PATH)

    assert (refused.value.field, str(refused.value).startswith(f"{PATH}: {field}: ")) == (field, True)
    assert reason in refused.value.reason


def test_a_document_that_is_not_an_object_is_refused() -> None:
    with pytest.raises(parse.FormatError, match=r"^doc\.json: must be an object, not a list$"):
        parse.parse_labels([], PATH)


UNKNOWN_KEYS = {
    "match": ("match.json", ["extras"], "extras"),
    "match grade": ("match.json", ["defects", 0, "notes"], "defects[0].notes"),
    "bundle": ("bundle.json", ["runs"], "runs"),
    "bundle side": ("bundle.json", ["sides", 1, "run"], "sides[1].run"),
    "bundle finding": ("bundle.json", ["sides", 0, "findings", 0, "arm"], "sides[0].findings[0].arm"),
    "verdict extra": ("verdict.json", ["sides", 0, "extra", 0, "by"], "sides[0].extra[0].by"),
}


@pytest.mark.parametrize(("name", "at", "field"), UNKNOWN_KEYS.values(), ids=UNKNOWN_KEYS.keys())
def test_a_contract_file_refuses_an_unknown_key(document: Load, name: str, at: list[str | int], field: str) -> None:
    doc = document(name)
    plant(at, "x")(doc)

    with pytest.raises(parse.FormatError) as refused:
        DOCUMENTS[name](doc, PATH)

    assert (refused.value.field, refused.value.reason.startswith("unknown key")) == (field, True)


DUPLICATE_IDS = {
    "label defect": ("labels.json", ["defects", 1, "id"], "D1", "defects[1].id"),
    "finding": ("findings.json", ["findings", 2, "id"], "F1", "findings[2].id"),
    "bundle defect": ("bundle.json", ["defects", 1, "id"], "D1", "defects[1].id"),
    "bundle side": ("bundle.json", ["sides", 1, "side"], "X", "sides[1].side"),
    "bundle finding": ("bundle.json", ["sides", 0, "findings", 1, "id"], "F1", "sides[0].findings[1].id"),
}


@pytest.mark.parametrize(("name", "at", "value", "field"), DUPLICATE_IDS.values(), ids=DUPLICATE_IDS.keys())
def test_an_id_defined_twice_is_refused(document: Load, name: str, at: list[str | int], value: str, field: str) -> None:
    doc = document(name)
    plant(at, value)(doc)

    with pytest.raises(parse.FormatError) as refused:
        DOCUMENTS[name](doc, PATH)

    assert (refused.value.field, refused.value.reason) == (field, f"{value!r} is defined twice")


@pytest.mark.parametrize(
    ("name", "outcome"),
    [("findings.json", "unparsed"), ("findings.json", "timeout"), ("findings.raw.json", "ok")],
    ids=["findings-but-unparsed", "findings-but-timeout", "raw-but-ok"],
)
def test_an_outcome_that_contradicts_the_files_form_is_refused(document: Load, name: str, outcome: str) -> None:
    with pytest.raises(parse.FormatError) as refused:
        parse.parse_findings(document(name) | {"outcome": outcome}, PATH)

    assert refused.value.field == "outcome"


def test_findings_that_record_no_outcome_are_refused(document: Load) -> None:
    findings = document("findings.json")
    del findings["outcome"]

    with pytest.raises(parse.FormatError) as refused:
        parse.parse_findings(findings, PATH)

    assert refused.value.field == "outcome"


@pytest.mark.parametrize("name", DOCUMENTS)
def test_a_newer_schema_version_is_refused(document: Load, name: str) -> None:
    with pytest.raises(parse.FormatError) as refused:
        DOCUMENTS[name](document(name) | {"schema_version": 2}, PATH)

    assert str(refused.value) == f"{PATH}: schema_version: 2 is newer than this tool reads (1)"


@pytest.mark.parametrize("name", DOCUMENTS)
def test_a_document_with_no_schema_version_reads_as_v1(document: Load, name: str) -> None:
    unversioned = document(name)
    assert "schema_version" not in unversioned

    assert DOCUMENTS[name](unversioned, PATH) == DOCUMENTS[name](unversioned | {"schema_version": 1}, PATH)


@pytest.mark.parametrize("version", ["1", True, 0, 1.5])
def test_a_schema_version_that_is_not_a_version_number_is_refused(document: Load, version: object) -> None:
    with pytest.raises(parse.FormatError) as refused:
        parse.parse_match(document("match.json") | {"schema_version": version}, PATH)

    assert refused.value.field == "schema_version"


SET_INFO = """\
description = "Synthetic."

[provenance]
kind = "test"
source = "/srv/sources/first"
imported = 2026-11-29
source_hash = "{hash}"

[policy]
fixer_sources = ["maintainer"]
detectable_from = ["diff"]
""".replace("{hash}", "ab" * 32)


def test_a_sets_file_parses() -> None:
    assert parse.parse_set_info(tomllib.loads(SET_INFO), PATH) == model.SetInfo(
        description="Synthetic.",
        provenance=model.Provenance(
            kind="test", source="/srv/sources/first", imported=date(2026, 11, 29), source_hash="ab" * 32
        ),
        policy=model.Policy(fixer_sources=("maintainer",), detectable_from=("diff",)),
    )


SET_INFO_FAULTS = {
    "no-fixer": (('["maintainer"]', "[]"), "policy.fixer_sources: must name at least one of maintainer, omh-qa"),
    "fixer-twice": (('["maintainer"]', '["maintainer", "maintainer"]'), "policy.fixer_sources[1]: 'maintainer' is"),
    "fixer-unknown": (('["maintainer"]', '["qa"]'), "policy.fixer_sources[0]: 'qa' is not one of maintainer, omh-qa"),
    "view-missing": (('detectable_from = ["diff"]\n', ""), "policy.detectable_from: is required"),
    "view-unknown": (('["diff"]', '["pr"]'), "policy.detectable_from[0]: 'pr' is not one of diff, tree, ask"),
    "date-time": (
        ("2026-11-29", "2026-11-29T10:00:00Z"),
        "provenance.imported: must be a date such as 2026-11-29, not",
    ),
    "hash": (("ab" * 32, "AB" * 32), "provenance.source_hash: " + repr("AB" * 32) + " is not a sha256"),
    "policy-key": (("[policy]", '[policy]\nambiguous_calls = "calls.toml"'), "policy.ambiguous_calls: unknown key"),
    "id-key": (('description = "Synthetic."', 'id = "first"\ndescription = "x"'), "id: unknown key"),
}


@pytest.mark.parametrize(("edit", "names"), SET_INFO_FAULTS.values(), ids=SET_INFO_FAULTS.keys())
def test_an_unusable_sets_file_is_refused_naming_the_field(edit: tuple[str, str], names: str) -> None:
    with pytest.raises(parse.FormatError) as refused:
        parse.parse_set_info(tomllib.loads(SET_INFO.replace(*edit)), PATH)

    assert str(refused.value).startswith(f"{PATH}: {names}")


def test_calls_parse_by_item_and_defect() -> None:
    calls = parse.parse_calls(tomllib.loads('[widgets-12]\nD1 = "keep"\nD2 = "out"\n\n[widgets-13]\nD1 = "drop"'), PATH)

    assert dict(calls) == {("widgets-12", "D1"): "keep", ("widgets-12", "D2"): "out", ("widgets-13", "D1"): "drop"}


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ('[widgets-12]\nD1 = "Keep"', "widgets-12.D1: 'Keep' is not one of keep, drop, out"),
        ('D1 = "keep"', "D1: must be an object, not a string"),
    ],
    ids=["call", "no-item-table"],
)
def test_an_unusable_calls_file_is_refused_naming_the_field(text: str, names: str) -> None:
    with pytest.raises(parse.FormatError) as refused:
        parse.parse_calls(tomllib.loads(text), PATH)

    assert str(refused.value) == f"{PATH}: {names}"


def test_a_suite_parses_in_order() -> None:
    assert parse.parse_suite({"sets": ["second", "first"]}, PATH) == model.Suite(sets=("second", "first"))


@pytest.mark.parametrize(
    ("value", "names"),
    [
        ({"sets": []}, "sets: must name at least one set"),
        ({"sets": ["first", "first"]}, "sets[1]: 'first' is defined twice"),
        ({"sets": ["../first"]}, "sets[0]: '../first' is not a name"),
        ({"sets": ["first"], "name": "pooled"}, "name: unknown key"),
    ],
    ids=["empty", "twice", "path", "key"],
)
def test_an_unusable_suite_is_refused_naming_the_field(value: dict[str, Any], names: str) -> None:
    with pytest.raises(parse.FormatError) as refused:
        parse.parse_suite(value, PATH)

    assert str(refused.value).startswith(f"{PATH}: {names}")


def test_a_recorded_list_cost_parses_beside_the_booked_one(document: Load) -> None:
    findings = parse.parse_findings(document("findings.json") | {"list_cost_usd": 1.5}, PATH)

    assert (findings.cost_usd, findings.list_cost_usd) == (0.42, 1.5)


RAN: dict[str, Any] = {
    "arm": "/arms/shipped.toml",
    "arm_sha256": "b" * 64,
    "role": "reviewer",
    "brief": "blind",
    "host": "shipped",
    "opencode": "2.5.1",
    "omh": {"commit": "e" * 40},
    "config_sha256": "c" * 64,
    "agent": "reviewer",
    "model": "provider-a/model-b#high",
    "system_sha256": "d" * 64,
    "tool_commit": None,
    "started": "2026-11-29",
}
MANIFEST: dict[str, Any] = {
    "schema_version": 1,
    "sets": [{"id": "first", "content_hash": "a" * 64}],
    "ran": RAN,
    "step_bound": 50,
}


def test_a_run_manifest_parses() -> None:
    assert parse.parse_run_manifest(MANIFEST, PATH) == model.RunManifest(
        sets=(model.RunSet(id="first", content_hash="a" * 64),),
        facts=model.RunFacts(
            arm="/arms/shipped.toml",
            arm_sha256="b" * 64,
            role="reviewer",
            brief="blind",
            host="shipped",
            opencode="2.5.1",
            omh=model.OmhCommit(commit="e" * 40),
            config_sha256="c" * 64,
            agent="reviewer",
            model="provider-a/model-b#high",
            system_sha256="d" * 64,
            tool_commit=None,
            started=date(2026, 11, 29),
        ),
        step_bound=50,
    )


@pytest.mark.parametrize(("held", "read"), [({}, None), ({"claude": None}, None), ({"claude": "2.1.326"}, "2.1.326")])
def test_a_run_manifest_reads_its_claude_code_version_where_it_records_one(
    held: dict[str, Any], read: str | None
) -> None:
    assert parse.parse_run_manifest(MANIFEST | {"ran": RAN | held}, PATH).facts.claude == read


@pytest.mark.parametrize(
    ("change", "names"),
    [
        ({"sets": []}, "sets: must name at least one set"),
        ({"sets": [{"id": "first", "content_hash": "a" * 64}] * 2}, "sets[1].id: 'first' is defined twice"),
        ({"step_bound": 0}, "step_bound: must be 1 or more, not 0"),
        ({"arm": "shipped"}, "arm: unknown key"),
        ({"ran": None}, "ran: is required"),
        ({"imported": {"source": "/kits/runs/gpt", "imported": "2026-11-29"}}, "imported: unknown key"),
        ({"ran": RAN | {"brief": "terse"}}, "ran.brief: 'terse' is not one of"),
        ({"ran": RAN | {"omh": {"release": "4.9.0"}}}, "ran.omh.release: unknown key"),
        ({"ran": RAN | {"omh": {"commit": "e" * 12}}}, "ran.omh.commit: '" + "e" * 12 + "' is not a full commit id"),
        ({"ran": {key: held for key, held in RAN.items() if key != "model"}}, "ran.model: is required"),
        ({"ran": RAN | {"started": "2026-02-30"}}, "ran.started: '2026-02-30' is not a date"),
    ],
    ids=[
        "no-set",
        "set-twice",
        "bound",
        "key",
        "no-facts",
        "kit-import",
        "brief",
        "release",
        "short-commit",
        "model-left-out",
        "no-such-day",
    ],
)
def test_an_unusable_run_manifest_is_refused_naming_the_field(change: dict[str, Any], names: str) -> None:
    value = {key: held for key, held in (MANIFEST | change).items() if held is not None}
    with pytest.raises(parse.FormatError) as refused:
        parse.parse_run_manifest(value, PATH)

    assert str(refused.value).startswith(f"{PATH}: {names}")


def test_a_step_reads_its_cost_and_tokens_and_reads_what_the_host_left_out_as_zero() -> None:
    event = {"type": "step_finish", "sessionID": "ses_1", "part": {"cost": None, "tokens": {"input": 3, "cache": {}}}}

    assert parse.parse_event(event, PATH) == model.Event(type="step_finish", session="ses_1", step=model.Usage(input=3))


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        ({"type": "text", "part": {"text": "Done."}}, model.Event(type="text", session=None, text="Done.")),
        (
            {"type": "error", "error": {"type": "unknown", "message": "ECONNREFUSED"}},
            model.Event(type="error", session=None, error="ECONNREFUSED"),
        ),
        (
            {
                "type": "tool_use",
                "part": {"tool": "read", "state": {"input": {"filePath": "/a"}, "output": "x", "error": "denied"}},
            },
            model.Event(
                type="tool_use",
                session=None,
                tool=model.ToolCall(name="read", input='{"filePath": "/a"}', reads="/a", output="x\ndenied"),
            ),
        ),
        ({"type": "step_start", "part": {}}, model.Event(type="step_start", session=None)),
    ],
    ids=["text", "error", "tool", "other"],
)
def test_each_event_type_reads_what_a_run_records_of_it(event: dict[str, Any], expected: model.Event) -> None:
    assert parse.parse_event(event, PATH) == expected


def test_an_event_whose_cost_is_not_a_number_is_refused() -> None:
    with pytest.raises(parse.FormatError, match=r"part\.cost: must be a finite number"):
        parse.parse_event({"type": "step_finish", "part": {"cost": "0.1"}}, PATH)


def test_a_rounds_grades_record_parses() -> None:
    value = {"applied": {"matchers": ["m1", "m2"], "applied": "2026-11-29", "settled": 2, "unsettled": 1}}

    applied = parse.parse_grades_info(value, PATH)

    assert applied == model.Applied(matchers=("m1", "m2"), applied=date(2026, 11, 29), settled=2, unsettled=1)
    assert applied.provisional


@pytest.mark.parametrize(
    ("value", "names"),
    [({}, "applied: is required"), ({"imported": {"source": "/kits", "imported": "2026-11-29"}}, "imported: unknown")],
    ids=["neither", "kit-import"],
)
def test_a_grades_record_that_was_not_applied_is_refused(value: dict[str, Any], names: str) -> None:
    with pytest.raises(parse.FormatError) as refused:
        parse.parse_grades_info(value, PATH)

    assert str(refused.value).startswith(f"{PATH}: {names}")


ROUND = {
    "runs": ["gpt-1", "kimi-1"],
    "sets": [{"id": "first", "content_hash": "a" * 64}],
    "matchers": ["m1", "m2"],
    "prepped": "2026-11-29",
    "tool_commit": None,
}


def test_a_round_manifest_parses() -> None:
    assert parse.parse_round_manifest(ROUND, PATH) == model.RoundManifest(
        runs=("gpt-1", "kimi-1"),
        sets=(model.RunSet(id="first", content_hash="a" * 64),),
        matchers=("m1", "m2"),
        prepped=date(2026, 11, 29),
        tool_commit=None,
    )


@pytest.mark.parametrize(
    ("change", "names"),
    [
        ({"runs": []}, "runs: must name at least one run"),
        ({"runs": ["gpt-1", "gpt-1"]}, r"runs\[1\]: 'gpt-1' is defined twice"),
        ({"runs": [f"r{number}" for number in range(27)]}, "runs: names 27 runs"),
        ({"runs": ["../gpt"]}, r"runs\[0\]: '../gpt' is not a name"),
        ({"matchers": ["m1"]}, "matchers: must name two matchers, not 1"),
        ({"matchers": ["m1", "m1"]}, r"matchers\[1\]: 'm1' is defined twice"),
        ({"sets": []}, "sets: must name at least one set"),
        ({"seed": 7}, "seed: unknown key"),
    ],
)
def test_an_unusable_round_manifest_is_refused_naming_the_field(change: dict[str, Any], names: str) -> None:
    with pytest.raises(parse.FormatError, match=names):
        parse.parse_round_manifest(ROUND | change, PATH)


def test_an_assignment_parses_by_item_and_side() -> None:
    value = {"seed": 7, "sides": {"widgets-1": {"X": "gpt-1", "Y": "kimi-1"}}}

    assert parse.parse_assignment(value, PATH) == model.Assignment(
        seed=7, sides={"widgets-1": {"X": "gpt-1", "Y": "kimi-1"}}
    )


@pytest.mark.parametrize(
    ("sides", "names"),
    [
        ({"widgets-1": {"x": "gpt-1"}}, "sides.widgets-1.x: is not one capital letter"),
        ({"widgets-1": {"X": "gpt-1", "Y": "gpt-1"}}, "'gpt-1' is defined twice"),
        ({"widgets-1": {"X": ""}}, "sides.widgets-1.X: '' is not a name"),
    ],
)
def test_an_unusable_assignment_is_refused_naming_the_field(sides: dict[str, Any], names: str) -> None:
    with pytest.raises(parse.FormatError, match=names):
        parse.parse_assignment({"seed": 7, "sides": sides}, PATH)


SETTLEMENT = {
    "key": "widgets-1",
    "side": "X",
    "defect": "D1",
    "grades": ["hit", "partial"],
    "final": "partial",
    "by": "maintainer",
    "settled_by": "call",
    "why": "vaguer",
}


def test_an_adjudication_parses() -> None:
    assert parse.parse_adjudication({"settlements": [SETTLEMENT]}, PATH) == (
        model.Settlement(
            key="widgets-1",
            side="X",
            defect="D1",
            grades=("hit", "partial"),
            final="partial",
            by="maintainer",
            settled_by="call",
            why="vaguer",
        ),
    )


@pytest.mark.parametrize(
    ("settlements", "names"),
    [
        ([SETTLEMENT | {"final": "miss"}], r"final: 'miss' is neither of the grades it settles between"),
        ([SETTLEMENT | {"grades": ["hit", "hit"]}], r"grades\[1\]: 'hit' is defined twice"),
        ([SETTLEMENT | {"grades": ["hit"]}], "grades: must hold the pair's two grades, not 1"),
        ([SETTLEMENT, SETTLEMENT], r"settlements\[1\]\.key, side, defect: 'widgets-1 X D1' is defined twice"),
        ([SETTLEMENT | {"settled_by": "vote"}], "settled_by: 'vote' is not one of matcher, call"),
    ],
)
def test_an_unusable_adjudication_is_refused_naming_the_field(settlements: list[Any], names: str) -> None:
    with pytest.raises(parse.FormatError, match=names):
        parse.parse_adjudication({"settlements": settlements}, PATH)


CALIBRATION = {
    "by": "maintainer",
    "splits": [{"matchers": ["m1", "r7"]}],
    "spots": [{"key": "widgets-1", "side": "X", "defect": "D1"}],
    "drawn": "2026-11-30",
    "tool_commit": None,
}
SAMPLE = {"matchers": ["m1", "m2"], "size": 40, "seed": 7}


def test_a_calibration_parses() -> None:
    assert parse.parse_calibration(CALIBRATION, PATH) == model.Calibration(
        by="maintainer",
        splits=(("m1", "r7"),),
        spots=(("widgets-1", "X", "D1"),),
        drawn=date(2026, 11, 30),
        tool_commit=None,
    )


def test_a_sampled_calibration_parses() -> None:
    sampled = {key: value for key, value in CALIBRATION.items() if key != "splits"} | {"sample": SAMPLE}

    assert parse.parse_calibration(sampled, PATH) == model.Calibration(
        by="maintainer",
        sample=model.Sample(matchers=("m1", "m2"), size=40, seed=7),
        spots=(("widgets-1", "X", "D1"),),
        drawn=date(2026, 11, 30),
        tool_commit=None,
    )


@pytest.mark.parametrize(
    ("change", "names"),
    [
        ({"sample": SAMPLE}, "must hold exactly one of splits and sample"),
        ({"splits": []}, "splits: must name at least one pair"),
        ({"splits": [{"matchers": ["m1", "maintainer"]}]}, r"splits\[0\]\.matchers: names maintainer, who calls"),
        ({"splits": [{"matchers": ["m1", "r7"]}] * 2}, r"splits\[1\]\.matchers: 'm1 r7' is defined twice"),
        ({"spots": []}, "spots: must hold at least one grade"),
        ({"spots": [CALIBRATION["spots"][0]] * 2}, r"spots\[1\]\.key, side, defect: 'widgets-1 X D1' is defined twice"),
        ({"spots": [{"key": "widgets-1", "side": "x", "defect": "D1"}]}, r"spots\[0\]\.side: 'x' is not one capital"),
        ({"by": "../me"}, "by: '../me' is not a name"),
        ({"seed": 7}, "seed: unknown key"),
    ],
)
def test_an_unusable_calibration_is_refused_naming_the_field(change: dict[str, Any], names: str) -> None:
    with pytest.raises(parse.FormatError, match=names):
        parse.parse_calibration(CALIBRATION | change, PATH)


@pytest.mark.parametrize(
    ("sample", "names"),
    [
        (None, "must hold exactly one of splits and sample"),
        (SAMPLE | {"size": 39}, "sample.size: must be an even number of 2 or more, not 39"),
        (SAMPLE | {"size": 0}, "sample.size: must be an even number of 2 or more, not 0"),
        (SAMPLE | {"matchers": ["m1", "maintainer"]}, r"sample\.matchers: names maintainer, who calls"),
        (SAMPLE | {"each": 20}, "sample.each: unknown key"),
        ({"matchers": ["m1", "m2"], "size": 40}, "sample.seed: is required"),
    ],
)
def test_an_unusable_sample_is_refused_naming_the_field(sample: dict[str, Any] | None, names: str) -> None:
    sampled: dict[str, Any] = {key: value for key, value in CALIBRATION.items() if key != "splits"}
    if sample is not None:
        sampled["sample"] = sample

    with pytest.raises(parse.FormatError, match=names):
        parse.parse_calibration(sampled, PATH)


def test_calls_on_a_calibration_parse_by_grade_with_an_empty_grade_as_uncalled() -> None:
    text = '["widgets-1".X."D 1"]\ngrade = "partial"\nwhy = "a risk"\n\n["widgets-1".Y."D 1"]\ngrade = ""\nwhy = ""\n'

    assert parse.parse_spot_calls(tomllib.loads(text), PATH) == {
        ("widgets-1", "X", "D 1"): model.SpotCall(grade="partial", why="a risk"),
        ("widgets-1", "Y", "D 1"): model.SpotCall(grade=None, why=""),
    }


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ('["widgets-1".X]\ngrade = ""\nwhy = ""\n', r"widgets-1\.X\.grade: must be an object"),
        ('["widgets-1".x."D1"]\ngrade = ""\nwhy = ""\n', r"widgets-1\.x: is not a side"),
        ('grade = "hit"\n', "grade: must be an object"),
        ('["widgets-1".X."D1"]\ngrade = "Hit"\nwhy = ""\n', "grade: 'Hit' is not one of hit, partial, miss"),
        ('["widgets-1".X."D1"]\ngrade = "hit"\n', "why: is required"),
    ],
)
def test_an_unusable_calls_file_of_a_calibration_is_refused_naming_the_field(text: str, names: str) -> None:
    with pytest.raises(parse.FormatError, match=names):
        parse.parse_spot_calls(tomllib.loads(text), PATH)


def test_an_attempt_parses_with_what_it_left_out_empty() -> None:
    assert parse.parse_attempt({"outcome": "failed", "detail": "stopped", "seconds": 2}, PATH) == model.Attempt(
        outcome="failed", detail="stopped", seconds=2.0
    )


def test_a_session_result_reads_what_a_matcher_records_and_ignores_the_rest() -> None:
    value = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "structured_output": {"sides": [], "nested": [1, None]},
        "total_cost_usd": 0.12,
        "num_turns": 5,
        "session_id": "s-1",
        "modelUsage": {"claude-haiku-5-5": {"inputTokens": 3}},
        "result": "done",
        "permission_denials": [{"tool_name": "Read"}],
    }

    assert parse.parse_session_result(value, PATH) == model.SessionResult(
        subtype="success",
        is_error=False,
        structured_output={"sides": [], "nested": [1, None]},
        text="done",
        cost_usd=0.12,
        turns=5,
        session="s-1",
        models=("claude-haiku-5-5",),
    )


def test_a_line_that_is_not_a_sessions_result_is_refused() -> None:
    with pytest.raises(parse.FormatError, match="'assistant' is not a session's result"):
        parse.parse_session_result({"type": "assistant", "subtype": "x"}, PATH)
