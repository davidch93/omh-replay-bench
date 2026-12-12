"""The boundary: one `parse_<type>(value, path)` per file shape, from a decoded JSON or TOML value to the typed model.

Every refusal is one `FormatError` naming the file, the field (as `defects[2].class`) and the reason. Two policies:

- **Keys.** A file written against one of this tool's own contracts (an arm, a bundle, a verdict, a match, a set's
  `set.toml`, a suite, a set's `briefs.json`, a run's `manifest.json`, a round's `manifest.json`, `grades.json` and
  `adjudication.json`, a matcher's record and attempts, a blinding assignment, a calibration and its calls, a host's
  `host.json`) refuses a key it does not know, so a misspelt key fails instead of being dropped. The kits' item, labels
  and findings files, what a host serves, the events a run streams, a field host store's messages and the result a
  matcher session prints, are read as projections: their writers recorded more than the engine reads, and the keys it
  does not read are ignored.
- **Ids.** An id another file cites is unique where it is defined: a label's defects, a run's findings, a bundle's
  defects, sides and side findings, and the items of a `briefs.json`. A verdict that grades a defect or a side twice
  parses, so `checks.check_verdict` can name it.

`schema_version` is read from every JSON document: absent means 1, and a newer version is refused.
"""

import contextlib
import hashlib
import json
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import PurePath
from types import MappingProxyType

from replay_bench.domain.model import (
    ASSESSMENTS,
    ATTEMPT_OUTCOMES,
    BRIEF_SHAPES,
    CALLS,
    COMMIT_KINDS,
    COMMIT_SIDES,
    COMMIT_SOURCES,
    DEFECT_CLASSES,
    DETECTABLE_FROM,
    GRADES,
    ORIGINS,
    OUTCOMES,
    ROLE_SHAPES,
    ROLES,
    RULINGS,
    SETTLED_BY,
    SEVERITIES,
    Applied,
    Arm,
    Assignment,
    Attempt,
    BriefSource,
    BriefsRecord,
    Bundle,
    BundleDefect,
    BundleSide,
    Calibration,
    Call,
    Calls,
    Defect,
    Dispatch,
    Event,
    Extra,
    Finding,
    Findings,
    GradedDefect,
    GradesInfo,
    HostBundle,
    HostCredential,
    HostRecord,
    HostServer,
    Issue,
    Item,
    ItemCommit,
    JsonValue,
    KitImport,
    LabelledCommit,
    LabelSet,
    Limits,
    Match,
    MatcherRecord,
    OmhBundle,
    OmhRelease,
    Policy,
    Provenance,
    Quest,
    RoundManifest,
    RunFacts,
    RunManifest,
    RunSet,
    Sample,
    Served,
    ServedAgent,
    ServedPlugin,
    SessionResult,
    SetInfo,
    Settlement,
    SideMatch,
    Spot,
    SpotCall,
    Suite,
    ToolCall,
    Usage,
    Verdict,
)

SCHEMA_VERSION = 1
"""The newest `schema_version` this tool reads, and the one it writes."""

SIDE = re.compile(r"[A-Z]")
"""A blinded side's name, matched whole: one capital letter, as `schema/verdict.v1.json` requires."""
SIDE_COUNT = 26
"""The most sides a bundle has, one per capital letter: the most runs one round grades."""

VERSION = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?")
"""A release version as npm spells it, matched whole: `4.9.0`, never `v4.9.0`."""

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
"""An arm's, a set's or a suite's name, matched whole. It names a directory or a file, so it holds no path separator
and does not start with a dot."""
NAME_SHAPE = "a name of letters, digits, '.', '_' and '-'"

SHA256 = re.compile(r"[0-9a-f]{64}")
"""A sha256 digest in lowercase hex, matched whole."""

ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
"""A date as a JSON file holds one, matched whole. `date.fromisoformat` alone also takes `20261129` and week dates."""

MODEL_PIN = re.compile(r"[^/\s]+/\S+")
"""A host model id, matched whole: `provider/model`."""

TOOL_PLACES = ("path", "filePath", "workdir", "command")
"""The keys of a tool call's input that say where it reads: a file tool's path (OpenCode 1 spells it `filePath`), a
shell's working directory, and a shell's command, whose words name its paths."""


class FormatError(ValueError):
    """A file whose content does not fit its shape. `field` is empty when the whole document is at fault."""

    def __init__(self, path: PurePath, field: str, reason: str) -> None:
        super().__init__(f"{path}: {field}: {reason}" if field else f"{path}: {reason}")
        self.path = path
        self.field = field
        self.reason = reason


def parse_item(value: object, path: PurePath) -> Item:
    """An `item.json` in either set's shape. Raises `FormatError`."""
    doc = _document(value, path)
    fetch = doc.table("fetch")
    return Item(
        key=doc.string("key", nonempty=True),
        repo=doc.string("repo", nonempty=True),
        head_ref=doc.string("head_ref", nonempty=True),
        base_ref=doc.string("base_ref", nonempty=True),
        pre_review_head=doc.string("pre_review_head", nonempty=True),
        fetch_base=fetch.string("base", nonempty=True),
        pr_body=doc.string("pr_body"),
        quests=doc.objects("quests", _quest),
        issues=doc.objects("issues", _issue),
        commits=doc.objects("commits", _item_commit),
        directory=doc.opt_string("directory"),
        after_commits=doc.opt_strings("after_commits"),
        quest_start_ms=doc.opt_integer("quest_start_ms"),
        note=doc.opt_string("note"),
    )


def parse_labels(value: object, path: PurePath) -> LabelSet:
    """A `labels.json`. Raises `FormatError`."""
    doc = _document(value, path)
    defects = doc.objects("defects", _defect)
    _refuse_duplicates(doc, "defects", [defect.id for defect in defects], "id")
    return LabelSet(
        key=doc.string("key", nonempty=True),
        labeler=doc.string("labeler"),
        commits=doc.objects("commits", _labelled_commit),
        defects=defects,
        no_defect_reason=doc.opt_string("no_defect_reason"),
    )


def parse_findings(value: object, path: PurePath) -> Findings:
    """A run's `<key>.findings.json`, in the findings form or the raw form. A file that records no `outcome` is an
    old kit's, whose outcome is `ok` when it holds a findings list and `unparsed` when it does not. A `ruling` is
    refused on any other outcome than `ok`. Raises `FormatError`."""
    doc = _document(value, path)
    findings = doc.objects("findings", _finding) if "findings" in doc.data else None
    if findings is not None:
        _refuse_duplicates(doc, "findings", [finding.id for finding in findings], "id")
    outcome = doc.opt_choice("outcome", OUTCOMES) or ("ok" if findings is not None else "unparsed")
    if (outcome == "ok") != (findings is not None):
        holds = "holds a findings list" if findings is not None else "holds no findings list"
        raise doc.error("outcome", f"{outcome!r}, but the file {holds}: only an ok item has findings")
    ruling = doc.opt_choice("ruling", RULINGS)
    if ruling is not None and outcome != "ok":
        raise doc.error("ruling", f"{ruling!r} on an item that ended {outcome!r}: only an ok item has a ruling")
    return Findings(
        outcome=outcome,
        findings=findings,
        raw=doc.opt_string("raw") or "",
        cost_usd=doc.opt_number("cost_usd"),
        list_cost_usd=doc.opt_number("list_cost_usd"),
        tokens_in=doc.opt_integer("tokens_in"),
        tokens_out=doc.opt_integer("tokens_out"),
        steps=doc.opt_integer("steps"),
        seconds=doc.opt_number("seconds"),
        leak_paths=doc.opt_strings("leak_paths") or (),
        ruling=ruling,
    )


def parse_match(value: object, path: PurePath) -> Match:
    """A run's `<key>.match.json`: one side's grades. Raises `FormatError`."""
    doc = _document(value, path)
    doc.only("schema_version", "defects", "extra")
    return _match(doc)


def parse_bundle(value: object, path: PurePath) -> Bundle:
    """A matcher's input bundle. Raises `FormatError`."""
    doc = _document(value, path)
    doc.only("schema_version", "key", "defects", "sides")
    defects = doc.objects("defects", _bundle_defect)
    _refuse_duplicates(doc, "defects", [defect.id for defect in defects], "id")
    sides = doc.objects("sides", _bundle_side)
    _refuse_duplicates(doc, "sides", [side.side for side in sides], "side")
    return Bundle(key=doc.string("key", nonempty=True), defects=defects, sides=sides)


def parse_verdict(value: object, path: PurePath) -> Verdict:
    """A matcher's verdict on one bundle, in `schema/verdict.v1.json`'s shape, which this parser and that schema
    accept and refuse alike. Raises `FormatError`."""
    doc = _document(value, path)
    doc.only("schema_version", "sides")
    return Verdict(sides=doc.objects("sides", _side_match))


def parse_arm(value: object, path: PurePath) -> Arm:
    """An arm, from its decoded TOML. A brief shape that is not its role's is refused. A `bundle` path is kept as
    written: `config.load_arm` resolves it. Raises `FormatError`."""
    doc = _Object.of(value, path, "")
    doc.only("name", "role", "brief", "host", "omh", "model", "limits")
    host = doc.table("host")
    host.only("opencode", "overlay")
    model = doc.opt_table("model")
    if model is not None:
        model.only("pin")
    omh = doc.table("omh")
    overlay = _json_table(host, "overlay")
    if "plugin" in overlay:
        raise host.error("overlay.plugin", "the host's plugin entry is built from [omh]: set OMH's options there")
    role, brief = doc.choice("role", ROLES), doc.choice("brief", BRIEF_SHAPES)
    if brief not in ROLE_SHAPES[role]:
        raise doc.error("brief", f"{brief!r} is not the {role}'s: it is given {', '.join(ROLE_SHAPES[role])}")
    return Arm(
        name=doc.matching("name", NAME, NAME_SHAPE),
        role=role,
        brief=brief,
        opencode=host.matching("opencode", VERSION, "a version such as 2.4.2"),
        omh=_omh(omh),
        limits=_limits(doc.table("limits")),
        model=model.matching("pin", MODEL_PIN, "a provider/model id") if model is not None else None,
        omh_options=_json_table(omh, "options"),
        overlay=overlay,
    )


def parse_set_info(value: object, path: PurePath) -> SetInfo:
    """A set's `set.toml`, from its decoded TOML. Raises `FormatError`."""
    doc = _Object.of(value, path, "")
    doc.only("description", "provenance", "policy")
    provenance = doc.table("provenance")
    provenance.only("kind", "source", "imported", "source_hash")
    policy = doc.table("policy")
    policy.only("fixer_sources")
    return SetInfo(
        description=doc.string("description"),
        provenance=Provenance(
            kind=provenance.string("kind", nonempty=True),
            source=provenance.string("source", nonempty=True),
            imported=provenance.local_date("imported"),
            source_hash=provenance.matching("source_hash", SHA256, "a sha256 in lowercase hex"),
        ),
        policy=Policy(fixer_sources=policy.choices("fixer_sources", COMMIT_SOURCES)),
    )


def parse_calls(value: object, path: PurePath) -> Calls:
    """A set's `calls.toml`, from its decoded TOML: one table per item key, mapping each called defect's id to its
    call. Raises `FormatError`."""
    doc = _Object.of(value, path, "")
    calls: dict[tuple[str, str], Call] = {}
    for key in doc.data:
        item = doc.table(key)
        for defect_id in item.data:
            calls[key, defect_id] = item.choice(defect_id, CALLS)
    return MappingProxyType(calls)


def parse_suite(value: object, path: PurePath) -> Suite:
    """A suite's TOML file. A set it names twice is refused. Raises `FormatError`."""
    doc = _Object.of(value, path, "")
    doc.only("sets")
    sets = doc.strings("sets")
    if not sets:
        raise doc.error("sets", "must name at least one set")
    for index, name in enumerate(sets):
        if not NAME.fullmatch(name):
            raise doc.error(f"sets[{index}]", f"{name!r} is not {NAME_SHAPE}")
    _refuse_duplicates(doc, "sets", list(sets))
    return Suite(sets=sets)


def parse_briefs(value: object, path: PurePath) -> BriefsRecord:
    """A role's `briefs.json` for a set. An item listed twice, or both with a brief and with none, is refused. Raises
    `FormatError`."""
    doc = _document(value, path)
    doc.only("schema_version", "searched", "briefs", "no_dispatch")
    searched = doc.strings("searched")
    for index, digest in enumerate(searched):
        if not SHA256.fullmatch(digest):
            raise doc.error(f"searched[{index}]", f"{digest!r} is not a sha256 in lowercase hex")
    briefs = doc.objects("briefs", _brief_source)
    no_dispatch = doc.strings("no_dispatch", nonempty=True)
    _refuse_duplicates(doc, "briefs", [brief.key for brief in briefs], "key")
    _refuse_duplicates(doc, "no_dispatch", list(no_dispatch))
    keys = {brief.key for brief in briefs}
    for index, key in enumerate(no_dispatch):
        if key in keys:
            raise doc.error(f"no_dispatch[{index}]", f"{key!r} has a brief")
    return BriefsRecord(searched=searched, briefs=briefs, no_dispatch=no_dispatch)


def parse_run_manifest(value: object, path: PurePath) -> RunManifest:
    """A run's `manifest.json`, of a run imported from a kit or of one `bench run` ran: exactly one of the two. A set
    it names twice is refused. Raises `FormatError`."""
    doc = _document(value, path)
    doc.only("schema_version", "sets", "imported", "ran", "step_bound")
    sets = doc.objects("sets", _run_set)
    if not sets:
        raise doc.error("sets", "must name at least one set")
    _refuse_duplicates(doc, "sets", [run_set.id for run_set in sets], "id")
    match "imported" in doc.data, "ran" in doc.data:
        case True, False:
            made: KitImport | RunFacts = _kit_import(doc.table("imported"))
        case False, True:
            made = _run_facts(doc.table("ran"))
        case _:
            raise doc.error("", "must hold exactly one of imported and ran")
    return RunManifest(sets=sets, made=made, step_bound=doc.opt_count("step_bound"))


def parse_grades_info(value: object, path: PurePath) -> GradesInfo:
    """A round's `grades.json` for one run, of grades imported from a kit or applied from the round's verdicts: exactly
    one of the two. Raises `FormatError`."""
    doc = _document(value, path)
    doc.only("schema_version", "imported", "applied")
    match "imported" in doc.data, "applied" in doc.data:
        case True, False:
            return GradesInfo(made=_kit_import(doc.table("imported")))
        case False, True:
            return GradesInfo(made=_applied(doc.table("applied")))
        case _:
            raise doc.error("", "must hold exactly one of imported and applied")


def parse_round_manifest(value: object, path: PurePath) -> RoundManifest:
    """A round's `manifest.json`, as `bench match prep` wrote it. A run or a set named twice is refused, and so are more
    runs than a bundle has sides. Raises `FormatError`."""
    doc = _document(value, path)
    doc.only("schema_version", "runs", "sets", "matchers", "prepped", "tool_commit")
    runs = doc.strings("runs")
    if not runs:
        raise doc.error("runs", "must name at least one run")
    if len(runs) > SIDE_COUNT:
        raise doc.error("runs", f"names {len(runs)} runs: a bundle has at most {SIDE_COUNT} sides")
    for index, run in enumerate(runs):
        if not NAME.fullmatch(run):
            raise doc.error(f"runs[{index}]", f"{run!r} is not {NAME_SHAPE}")
    _refuse_duplicates(doc, "runs", list(runs))
    sets = doc.objects("sets", _run_set)
    if not sets:
        raise doc.error("sets", "must name at least one set")
    _refuse_duplicates(doc, "sets", [covered.id for covered in sets], "id")
    return RoundManifest(
        runs=runs,
        sets=sets,
        matchers=_pair(doc, "matchers"),
        prepped=doc.iso_date("prepped"),
        tool_commit=doc.nullable_string("tool_commit"),
    )


def parse_assignment(value: object, path: PurePath) -> Assignment:
    """A round's blinding assignment: by item key, each side's run. Raises `FormatError`."""
    doc = _document(value, path)
    doc.only("schema_version", "seed", "sides")
    table = doc.table("sides")
    sides: dict[str, Mapping[str, str]] = {}
    for key in table.data:
        item = table.table(key)
        runs: dict[str, str] = {}
        for side in item.data:
            if not SIDE.fullmatch(side):
                raise item.error(side, "is not one capital letter")
            runs[side] = item.matching(side, NAME, NAME_SHAPE)
        _refuse_duplicates(item, "", list(runs.values()))
        sides[key] = MappingProxyType(runs)
    return Assignment(seed=doc.integer("seed"), sides=MappingProxyType(sides))


def parse_matcher_record(value: object, path: PurePath) -> MatcherRecord:
    """A matcher's `matcher.json`, as `bench match grade` wrote it. Raises `FormatError`."""
    doc = _document(value, path)
    doc.only("schema_version", "model", "claude", "prompt_sha256", "schema_sha256")
    return MatcherRecord(
        model=doc.string("model", nonempty=True),
        claude=doc.string("claude", nonempty=True),
        prompt_sha256=doc.matching("prompt_sha256", SHA256, "a sha256 in lowercase hex"),
        schema_sha256=doc.matching("schema_sha256", SHA256, "a sha256 in lowercase hex"),
    )


def parse_attempt(value: object, where: PurePath) -> Attempt:
    """One decoded line of a matcher's `<key>.attempts.jsonl`. Raises `FormatError`."""
    doc = _document(value, where)
    doc.only(
        "schema_version", "outcome", "detail", "seconds", "cost_usd", "turns", "session", "models", "problems", "output"
    )
    seconds = doc.opt_number("seconds")
    if seconds is None:
        raise doc.error("seconds", "is required")
    return Attempt(
        outcome=doc.choice("outcome", ATTEMPT_OUTCOMES),
        detail=doc.string("detail"),
        seconds=seconds,
        cost_usd=None if doc.data.get("cost_usd") is None else doc.opt_number("cost_usd"),
        turns=None if doc.data.get("turns") is None else doc.integer("turns"),
        session=doc.nullable_string("session") if "session" in doc.data else None,
        models=doc.opt_strings("models") or (),
        problems=doc.opt_strings("problems") or (),
        output=_json(doc, "output", doc.data.get("output")),
    )


def parse_adjudication(value: object, path: PurePath) -> tuple[Settlement, ...]:
    """A round's `adjudication.json`: its settlements, one per disputed grade at most. A settlement whose final grade is
    not one of the two it settles between is refused. Raises `FormatError`."""
    doc = _document(value, path)
    doc.only("schema_version", "settlements")
    settlements = doc.objects("settlements", _settlement)
    _refuse_duplicates(
        doc, "settlements", [f"{entry.key} {entry.side} {entry.defect}" for entry in settlements], "key, side, defect"
    )
    return settlements


def parse_calibration(value: object, path: PurePath) -> Calibration:
    """A calibration's `calibration.json`, as `bench match draw` wrote it: drawn by splits or by a sample, exactly one.
    A spot drawn twice is refused, and so is a pair that names one matcher twice or the person who calls, and a sample
    of an odd size. Raises `FormatError`."""
    doc = _document(value, path)
    doc.only("schema_version", "by", "splits", "sample", "spots", "drawn", "tool_commit")
    by = doc.matching("by", NAME, NAME_SHAPE)
    splits: tuple[tuple[str, str], ...] = ()
    sample: Sample | None = None
    match "splits" in doc.data, "sample" in doc.data:
        case True, False:
            splits = doc.objects("splits", lambda obj: _split(obj, by))
            if not splits:
                raise doc.error("splits", "must name at least one pair")
            _refuse_duplicates(doc, "splits", [" ".join(pair) for pair in splits], "matchers")
        case False, True:
            sample = _sample(doc.table("sample"), by)
        case _:
            raise doc.error("", "must hold exactly one of splits and sample")
    spots = doc.objects("spots", _spot)
    if not spots:
        raise doc.error("spots", "must hold at least one grade")
    _refuse_duplicates(doc, "spots", [" ".join(spot) for spot in spots], "key, side, defect")
    return Calibration(
        by=by,
        splits=splits,
        sample=sample,
        spots=spots,
        drawn=doc.iso_date("drawn"),
        tool_commit=doc.nullable_string("tool_commit"),
    )


def parse_spot_calls(value: object, path: PurePath) -> Mapping[Spot, SpotCall]:
    """A calibration's `calls.toml`, from its decoded TOML: one table per grade, nested by item key, side and defect id
    (`["<key>"."<side>"."<defect>"]`), holding its `grade` (empty until it is called) and `why`. Raises
    `FormatError`."""
    doc = _Object.of(value, path, "")
    calls: dict[Spot, SpotCall] = {}
    for key in doc.data:
        item = doc.table(key)
        for side in item.data:
            if not SIDE.fullmatch(side):
                raise item.error(side, "is not a side: one capital letter")
            sided = item.table(side)
            for defect in sided.data:
                table = sided.table(defect)
                table.only("grade", "why")
                grade = table.string("grade")
                calls[key, side, defect] = SpotCall(
                    grade=table.choice("grade", GRADES) if grade else None, why=table.string("why")
                )
    return MappingProxyType(calls)


def parse_session_result(value: object, where: PurePath) -> SessionResult:
    """The decoded line `claude -p --output-format json` prints at a session's end. A projection: of the result's many
    keys only what a matcher records is read. Raises `FormatError`."""
    doc = _Object.of(value, where, "")
    if doc.data.get("type") != "result":
        raise doc.error("type", f"{doc.data.get('type')!r} is not a session's result")
    usage = doc.data.get("modelUsage")
    return SessionResult(
        subtype=doc.string("subtype", nonempty=True),
        is_error=doc.opt_boolean("is_error") or False,
        structured_output=_json(doc, "structured_output", doc.data.get("structured_output")),
        text=_text(doc.data.get("result")),
        cost_usd=None if doc.data.get("total_cost_usd") is None else doc.opt_number("total_cost_usd"),
        turns=None if doc.data.get("num_turns") is None else doc.integer("num_turns"),
        session=None if doc.data.get("session_id") is None else doc.string("session_id"),
        models=tuple(usage) if isinstance(usage, dict) else (),
    )


def parse_host_base(value: object, path: PurePath) -> Mapping[str, JsonValue]:
    """The config base every host's `opencode.jsonc` is built on: an object of the host's own config keys, read as
    written. It cannot hold `plugin`, which each host builds from its arm. Raises `FormatError`."""
    doc = _Object.of(value, path, "")
    if "plugin" in doc.data:
        raise doc.error("plugin", "the host's plugin entry is built from each arm's [omh]: leave it out of the base")
    return MappingProxyType({key: _json(doc, key, inner) for key, inner in doc.data.items()})


def parse_host_record(value: object, path: PurePath) -> HostRecord:
    """A host's `host.json`. Raises `FormatError`."""
    doc = _document(value, path)
    doc.only(
        "schema_version", "arm", "arm_sha256", "opencode", "omh", "base_sha256", "config_sha256", "credential", "server"
    )
    omh = doc.table("omh")
    omh.only("release", "bundle", "tree_hash")
    credential = doc.opt_table("credential")
    server = doc.opt_table("server")
    if credential is not None:
        credential.only("integration", "id")
    if server is not None:
        server.only("url", "pid")
    return HostRecord(
        arm=doc.string("arm", nonempty=True),
        arm_sha256=doc.matching("arm_sha256", SHA256, "a sha256 in lowercase hex"),
        opencode=doc.matching("opencode", VERSION, "a version such as 2.4.2"),
        omh=_host_omh(omh),
        base_sha256=doc.matching("base_sha256", SHA256, "a sha256 in lowercase hex"),
        config_sha256=doc.matching("config_sha256", SHA256, "a sha256 in lowercase hex"),
        credential=None
        if credential is None
        else HostCredential(
            integration=credential.string("integration", nonempty=True), id=credential.string("id", nonempty=True)
        ),
        server=None if server is None else HostServer(url=server.string("url", nonempty=True), pid=_pid(server)),
    )


def parse_served(opencode: str, plugins: object, agents: object, where: PurePath) -> Served:
    """What a host serves, from the bodies of its `GET /api/plugin` and `GET /api/agent`, beside the version its CLI
    reports. `where` names the host in a refusal. Raises `FormatError`."""
    return Served(
        opencode=opencode,
        plugins=_Object.of(plugins, where, "plugins").objects("data", _served_plugin),
        agents=_Object.of(agents, where, "agents").objects("data", _served_agent),
    )


def parse_event(value: object, where: PurePath) -> Event:
    """One decoded line of `opencode run --format json`. A projection, as the host's own reads are: a `step_finish`'s
    cost and tokens, a `text`'s text, a `tool_use`'s input, where it reads, output and error, an `error`'s message, and
    of any other type only the type. A cost or count the host leaves out or writes as null reads as 0. Raises
    `FormatError`."""
    doc = _Object.of(value, where, "")
    kind = doc.string("type", nonempty=True)
    session = None if doc.data.get("sessionID") is None else doc.string("sessionID")
    part = doc.opt_table("part") if doc.data.get("part") is not None else None
    match kind:
        case "step_finish" if part is not None:
            tokens = part.opt_table("tokens") if part.data.get("tokens") is not None else None
            cache = tokens.opt_table("cache") if tokens is not None and tokens.data.get("cache") is not None else None
            return Event(
                type=kind,
                session=session,
                step=Usage(
                    booked_usd=part.number_or_zero("cost"),
                    input=tokens.count_or_zero("input") if tokens else 0,
                    output=tokens.count_or_zero("output") if tokens else 0,
                    reasoning=tokens.count_or_zero("reasoning") if tokens else 0,
                    cache_read=cache.count_or_zero("read") if cache else 0,
                    cache_write=cache.count_or_zero("write") if cache else 0,
                ),
            )
        case "text" if part is not None:
            return Event(type=kind, session=session, text=_text(part.data.get("text")))
        case "tool_use" if part is not None and isinstance(state := part.data.get("state"), dict):
            sent = state.get("input")
            named = sent if isinstance(sent, dict) else {}
            places = [place for key in TOOL_PLACES if isinstance(place := named.get(key), str)]
            call = ToolCall(
                input=json.dumps(sent, ensure_ascii=False),
                reads="\n".join(places),
                output=f"{_text(state.get('output'))}\n{_text(state.get('error'))}",
            )
            return Event(type=kind, session=session, tool=call)
        case "error":
            error = doc.data.get("error")
            message = error.get("message") if isinstance(error, dict) else error
            return Event(type=kind, session=session, error=_text(message) or _text(error) or "an error with no message")
        case _:
            return Event(type=kind, session=session)


def parse_dispatches(value: object, where: PurePath) -> tuple[Dispatch, ...]:
    """The sessions an assistant message's `subagent` calls started, from the message's `data` in an OpenCode 2 store.
    A projection: of each call, the agent and brief of its input, the session its metadata names and its own time. A
    call that started no session, as one the host refused before it ran, is no dispatch. Raises `FormatError`."""
    doc = _Object.of(value, where, "")
    dispatches: list[Dispatch] = []
    for part in doc.objects("content", lambda part: part):
        if part.data.get("type") != "tool" or part.data.get("name") != "subagent":
            continue
        state = part.table("state")
        metadata = state.opt_table("metadata")
        if metadata is None or metadata.data.get("sessionID") is None:
            continue
        sent = state.table("input")
        dispatches.append(
            Dispatch(
                agent=sent.string("agent", nonempty=True),
                session=metadata.string("sessionID", nonempty=True),
                called_ms=part.table("time").integer("created"),
                prompt=sent.string("prompt"),
            )
        )
    return tuple(dispatches)


def _text(value: object) -> str:
    """A text field of an event as the host wrote it: a string as it is, nothing as empty, anything else as JSON."""
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _brief_source(obj: _Object) -> BriefSource:
    obj.only("key", "quest", "dispatch", "called_ms", "store_sha256")
    return BriefSource(
        key=obj.string("key", nonempty=True),
        quest=obj.string("quest", nonempty=True),
        dispatch=obj.string("dispatch", nonempty=True),
        called_ms=obj.integer("called_ms"),
        store_sha256=obj.matching("store_sha256", SHA256, "a sha256 in lowercase hex"),
    )


def _quest(obj: _Object) -> Quest:
    return Quest(
        id=obj.string("id", nonempty=True),
        ask=obj.string("ask"),
        done_claim=obj.string("done_claim"),
        model=obj.opt_string("model"),
        later_user_messages=obj.opt_strings("later_user_messages") or (),
    )


def _issue(obj: _Object) -> Issue:
    return Issue(
        number=obj.integer("number"),
        title=obj.string("title"),
        body_at_quest_start=obj.string("body_at_quest_start"),
        created=None if obj.data.get("created") is None else obj.string("created"),
    )


def _item_commit(obj: _Object) -> ItemCommit:
    return ItemCommit(
        oid=obj.string("oid", nonempty=True),
        side=obj.choice("side", COMMIT_SIDES),
        headline=obj.string("headline"),
        body=obj.string("body"),
        merge=obj.opt_boolean("merge"),
    )


def _labelled_commit(obj: _Object) -> LabelledCommit:
    return LabelledCommit(
        oid=obj.string("oid", nonempty=True),
        source=obj.choice("source", COMMIT_SOURCES),
        kind=obj.choice("kind", COMMIT_KINDS),
        note=obj.string("note"),
    )


def _defect(obj: _Object) -> Defect:
    return Defect(
        id=obj.string("id", nonempty=True),
        statement=obj.string("statement"),
        where=obj.strings("where"),
        class_=obj.choice("class", DEFECT_CLASSES),
        severity=obj.choice("severity", SEVERITIES),
        detectable_from=obj.choice("detectable_from", DETECTABLE_FROM),
        origin=obj.choice("origin", ORIGINS),
        fixed_by=obj.strings("fixed_by", nonempty=True),
        evidence=obj.string("evidence"),
        ambiguous=obj.boolean("ambiguous"),
        ambiguity=obj.string("ambiguity"),
    )


def _finding(obj: _Object) -> Finding:
    return Finding(
        id=obj.string("id", nonempty=True),
        statement=obj.string("statement"),
        where=obj.strings("where"),
        severity=obj.opt_choice("severity", SEVERITIES),
    )


def _strict_finding(obj: _Object) -> Finding:
    obj.only("id", "statement", "where", "severity")
    return _finding(obj)


def _match(obj: _Object) -> Match:
    return Match(defects=obj.objects("defects", _graded_defect), extra=obj.objects("extra", _extra))


def _graded_defect(obj: _Object) -> GradedDefect:
    obj.only("id", "verdict", "findings", "note")
    return GradedDefect(
        id=obj.string("id", nonempty=True),
        verdict=obj.choice("verdict", GRADES),
        findings=obj.strings("findings", nonempty=True),
        note=obj.string("note"),
    )


def _extra(obj: _Object) -> Extra:
    obj.only("finding", "note", "assessment", "why")
    return Extra(
        finding=obj.string("finding", nonempty=True),
        note=obj.string("note"),
        assessment=obj.choice("assessment", ASSESSMENTS),
        why=obj.string("why"),
    )


def _bundle_defect(obj: _Object) -> BundleDefect:
    obj.only("id", "statement", "where", "class", "severity", "evidence")
    return BundleDefect(
        id=obj.string("id", nonempty=True),
        statement=obj.string("statement"),
        where=obj.strings("where"),
        class_=obj.choice("class", DEFECT_CLASSES),
        severity=obj.choice("severity", SEVERITIES),
        evidence=obj.string("evidence"),
    )


def _bundle_side(obj: _Object) -> BundleSide:
    obj.only("side", "findings", "raw", "note")
    findings = obj.objects("findings", _strict_finding) if "findings" in obj.data else None
    if findings is not None:
        _refuse_duplicates(obj, "findings", [finding.id for finding in findings], "id")
    return BundleSide(
        side=obj.matching("side", SIDE, "one capital letter"),
        findings=findings,
        raw=obj.opt_string("raw") or "",
        note=obj.opt_string("note") or "",
    )


def _side_match(obj: _Object) -> SideMatch:
    obj.only("side", "defects", "extra")
    return SideMatch(side=obj.matching("side", SIDE, "one capital letter"), match=_match(obj))


def _run_set(obj: _Object) -> RunSet:
    obj.only("id", "content_hash")
    return RunSet(
        id=obj.matching("id", NAME, NAME_SHAPE),
        content_hash=obj.matching("content_hash", SHA256, "a sha256 in lowercase hex"),
    )


def _run_facts(obj: _Object) -> RunFacts:
    obj.only(
        "arm",
        "arm_sha256",
        "role",
        "brief",
        "host",
        "opencode",
        "omh",
        "config_sha256",
        "agent",
        "model",
        "system_sha256",
        "tool_commit",
        "started",
    )
    omh = obj.table("omh")
    omh.only("release", "bundle", "tree_hash")
    return RunFacts(
        arm=obj.string("arm", nonempty=True),
        arm_sha256=obj.matching("arm_sha256", SHA256, "a sha256 in lowercase hex"),
        role=obj.choice("role", ROLES),
        brief=obj.choice("brief", BRIEF_SHAPES),
        host=obj.matching("host", NAME, NAME_SHAPE),
        opencode=obj.matching("opencode", VERSION, "a version such as 2.4.2"),
        omh=_host_omh(omh),
        config_sha256=obj.matching("config_sha256", SHA256, "a sha256 in lowercase hex"),
        agent=obj.string("agent", nonempty=True),
        model=obj.nullable_string("model"),
        system_sha256=None
        if obj.data.get("system_sha256") is None
        else obj.matching("system_sha256", SHA256, "a sha256 in lowercase hex"),
        tool_commit=obj.nullable_string("tool_commit"),
        started=obj.iso_date("started"),
    )


def _applied(obj: _Object) -> Applied:
    obj.only("matchers", "applied", "settled", "unsettled")
    settled, unsettled = obj.integer("settled"), obj.integer("unsettled")
    if settled < 0 or unsettled < 0:
        raise obj.error("settled" if settled < 0 else "unsettled", "must not be below 0")
    return Applied(
        matchers=_pair(obj, "matchers"), applied=obj.iso_date("applied"), settled=settled, unsettled=unsettled
    )


def _pair(obj: _Object, key: str) -> tuple[str, str]:
    names = obj.strings(key)
    if len(names) != 2:
        raise obj.error(key, f"must name two matchers, not {len(names)}")
    for index, name in enumerate(names):
        if not NAME.fullmatch(name):
            raise obj.error(f"{key}[{index}]", f"{name!r} is not {NAME_SHAPE}")
    _refuse_duplicates(obj, key, list(names))
    return names[0], names[1]


def _split(obj: _Object, by: str) -> tuple[str, str]:
    obj.only("matchers")
    return _drawn_from(obj, by)


def _sample(obj: _Object, by: str) -> Sample:
    obj.only("matchers", "size", "seed")
    size = obj.integer("size")
    if size < 2 or size % 2:
        raise obj.error("size", f"must be an even number of 2 or more, not {size}")
    return Sample(matchers=_drawn_from(obj, by), size=size, seed=obj.integer("seed"))


def _drawn_from(obj: _Object, by: str) -> tuple[str, str]:
    pair = _pair(obj, "matchers")
    if by in pair:
        raise obj.error("matchers", f"names {by}, who calls the grades: name two of the round's matchers")
    return pair


def _spot(obj: _Object) -> Spot:
    obj.only("key", "side", "defect")
    return (
        obj.string("key", nonempty=True),
        obj.matching("side", SIDE, "one capital letter"),
        obj.string("defect", nonempty=True),
    )


def _settlement(obj: _Object) -> Settlement:
    obj.only("key", "side", "defect", "grades", "final", "by", "settled_by", "why")
    grades = obj.choices("grades", GRADES)
    if len(grades) != 2:
        raise obj.error("grades", f"must hold the pair's two grades, not {len(grades)}")
    first, second = grades
    final = obj.choice("final", GRADES)
    if final not in (first, second):
        raise obj.error("final", f"{final!r} is neither of the grades it settles between, {first} and {second}")
    return Settlement(
        key=obj.string("key", nonempty=True),
        side=obj.matching("side", SIDE, "one capital letter"),
        defect=obj.string("defect", nonempty=True),
        grades=(first, second),
        final=final,
        by=obj.string("by", nonempty=True),
        settled_by=obj.choice("settled_by", SETTLED_BY),
        why=obj.string("why"),
    )


def _kit_import(obj: _Object) -> KitImport:
    obj.only("source", "imported")
    return KitImport(source=obj.string("source", nonempty=True), imported=obj.iso_date("imported"))


def _omh(obj: _Object) -> OmhRelease | OmhBundle:
    obj.only("release", "bundle", "options")
    match "release" in obj.data, "bundle" in obj.data:
        case True, True:
            raise obj.error("", "holds both release and bundle: an arm serves exactly one OMH")
        case True, False:
            return OmhRelease(version=obj.matching("release", VERSION, "a version such as 4.9.0"))
        case False, True:
            return OmhBundle(dist=PurePath(obj.string("bundle", nonempty=True)))
        case _:
            raise obj.error("", "names no OMH: give release or bundle")


def _limits(obj: _Object) -> Limits:
    obj.only("timeout_s", "budget_usd", "jobs")
    return Limits(
        timeout_s=obj.positive("timeout_s"), budget_usd=obj.positive("budget_usd"), jobs=obj.opt_count("jobs") or 1
    )


def _json_table(obj: _Object, key: str) -> Mapping[str, JsonValue]:
    """An optional raw table, as JSON: empty when the key is absent."""
    table = obj.opt_table(key)
    if table is None:
        return MappingProxyType({})
    return MappingProxyType({inner: _json(table, inner, value) for inner, value in table.data.items()})


def _host_omh(obj: _Object) -> OmhRelease | HostBundle:
    if "release" in obj.data:
        obj.only("release")
        return OmhRelease(version=obj.matching("release", VERSION, "a version such as 4.9.0"))
    obj.only("bundle", "tree_hash")
    return HostBundle(
        source=obj.string("bundle", nonempty=True),
        tree_hash=obj.matching("tree_hash", SHA256, "a sha256 in lowercase hex"),
    )


def _pid(obj: _Object) -> int:
    pid = obj.integer("pid")
    if pid < 2:
        raise obj.error("pid", f"{pid} names no process this tool started")
    return pid


def _served_plugin(obj: _Object) -> ServedPlugin:
    source, state = obj.table("source"), obj.table("state")
    return ServedPlugin(
        source=source.string("type", nonempty=True),
        status=state.string("status", nonempty=True),
        id=obj.opt_string("id"),
        target=source.opt_string("target"),
        version=source.opt_string("version"),
        path=source.opt_string("path"),
        error=state.opt_string("error"),
    )


def _served_agent(obj: _Object) -> ServedAgent:
    # The host writes null for an agent with no model or no step bound, and no `system` key for one with no prompt.
    model, steps, system = obj.data.get("model"), obj.data.get("steps"), obj.opt_string("system")
    return ServedAgent(
        id=obj.string("id", nonempty=True),
        model=None if model is None else _served_model(_Object.of(model, obj.path, obj.name("model"))),
        system_sha256=None if system is None else hashlib.sha256(system.encode()).hexdigest(),
        steps=None if steps is None else obj.integer("steps"),
    )


def _served_model(obj: _Object) -> str:
    """A served model in a pin's spelling: `provider/model`, then `#variant` where the host names one."""
    model = f"{obj.string('providerID', nonempty=True)}/{obj.string('id', nonempty=True)}"
    variant = obj.opt_string("variant")
    return model if variant is None else f"{model}#{variant}"


def _json(obj: _Object, key: str, value: object) -> JsonValue:
    """`value` as JSON, refused where the host's JSON config could not hold it: a TOML date or time, or a non-finite
    float, which `json.dumps` would write as invalid JSON."""
    match value:
        case None:
            return None
        case float() if not math.isfinite(value):
            raise obj.error(key, f"{value} has no JSON form")
        case str() | bool() | int() | float():
            return value
        case list():
            return [_json(obj, f"{key}[{index}]", inner) for index, inner in enumerate(value)]
        case dict():
            return {inner_key: _json(obj, f"{key}.{inner_key}", inner) for inner_key, inner in value.items()}
        case _:
            raise obj.error(key, f"a {type(value).__name__} has no JSON form")


def _refuse_duplicates(obj: _Object, key: str, ids: list[str], id_field: str = "") -> None:
    seen: set[str] = set()
    for index, value in enumerate(ids):
        if value in seen:
            field = f"{key}[{index}].{id_field}" if id_field else f"{key}[{index}]"
            raise obj.error(field, f"{value!r} is defined twice")
        seen.add(value)


def _document(value: object, path: PurePath) -> _Object:
    doc = _Object.of(value, path, "")
    version = doc.data.get("schema_version", SCHEMA_VERSION)
    if isinstance(version, float) and version.is_integer():
        version = int(version)  # JSON's 1.0 is 1, as the verdict schema's `const` reads it
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise doc.error("schema_version", f"{version!r} is not a version number")
    if version > SCHEMA_VERSION:
        raise doc.error("schema_version", f"{version} is newer than this tool reads ({SCHEMA_VERSION})")
    return doc


@dataclass(frozen=True, slots=True)
class _Object:
    """One JSON or TOML object being read, and where it sits, so each refusal names its field."""

    data: Mapping[str, object]
    path: PurePath
    at: str

    @classmethod
    def of(cls, value: object, path: PurePath, at: str) -> _Object:
        if not isinstance(value, dict):
            raise FormatError(path, at, f"must be an object, not {_kind(value)}")
        return cls(value, path, at)

    def error(self, key: str, reason: str) -> FormatError:
        return FormatError(self.path, self.name(key), reason)

    def name(self, key: str) -> str:
        return f"{self.at}.{key}" if self.at and key else self.at or key

    def only(self, *known: str) -> None:
        if unknown := sorted(self.data.keys() - set(known)):
            raise self.error(unknown[0], f"unknown key (known: {', '.join(known)})")

    def string(self, key: str, *, nonempty: bool = False) -> str:
        return _string(self.required(key), self, key, nonempty=nonempty)

    def opt_string(self, key: str) -> str | None:
        return None if key not in self.data else self.string(key)

    def nullable_string(self, key: str) -> str | None:
        """A string, or null: the key must be there."""
        return None if self.required(key) is None else self.string(key)

    def matching(self, key: str, pattern: re.Pattern[str], shape: str) -> str:
        value = self.string(key)
        if not pattern.fullmatch(value):
            raise self.error(key, f"{value!r} is not {shape}")
        return value

    def strings(self, key: str, *, nonempty: bool = False) -> tuple[str, ...]:
        values = self.required(key)
        if not isinstance(values, list):
            raise self.error(key, f"must be a list of strings, not {_kind(values)}")
        return tuple(_string(value, self, f"{key}[{index}]", nonempty=nonempty) for index, value in enumerate(values))

    def opt_strings(self, key: str) -> tuple[str, ...] | None:
        return None if key not in self.data else self.strings(key)

    def choice[T: str](self, key: str, allowed: tuple[T, ...]) -> T:
        return self._one_of(key, self.string(key), allowed)

    def choices[T: str](self, key: str, allowed: tuple[T, ...]) -> tuple[T, ...]:
        """A non-empty list of distinct values from `allowed`."""
        values = self.strings(key)
        if not values:
            raise self.error(key, f"must name at least one of {', '.join(allowed)}")
        _refuse_duplicates(self, key, list(values))
        return tuple(self._one_of(f"{key}[{index}]", value, allowed) for index, value in enumerate(values))

    def _one_of[T: str](self, key: str, value: str, allowed: tuple[T, ...]) -> T:
        for option in allowed:
            if value == option:
                return option
        raise self.error(key, f"{value!r} is not one of {', '.join(allowed)}")

    def opt_choice[T: str](self, key: str, allowed: tuple[T, ...]) -> T | None:
        return None if key not in self.data else self.choice(key, allowed)

    def boolean(self, key: str) -> bool:
        value = self.required(key)
        if not isinstance(value, bool):
            raise self.error(key, f"must be true or false, not {_kind(value)}")
        return value

    def opt_boolean(self, key: str) -> bool | None:
        return None if key not in self.data else self.boolean(key)

    def integer(self, key: str) -> int:
        value = self.required(key)
        if isinstance(value, bool) or not isinstance(value, int):
            raise self.error(key, f"must be an integer, not {_kind(value)}")
        return value

    def opt_integer(self, key: str) -> int | None:
        return None if key not in self.data else self.integer(key)

    def local_date(self, key: str) -> date:
        """A TOML local date, as `2026-11-29`: never a date-time."""
        value = self.required(key)
        if isinstance(value, datetime) or not isinstance(value, date):
            raise self.error(key, f"must be a date such as 2026-11-29, not {_kind(value)}")
        return value

    def iso_date(self, key: str) -> date:
        """A date written as a JSON string, as `2026-11-29`."""
        value = self.string(key)
        if ISO_DATE.fullmatch(value):
            with contextlib.suppress(ValueError):  # 2026-02-30 has the shape and names no day: refused below
                return date.fromisoformat(value)
        raise self.error(key, f"{value!r} is not a date such as 2026-11-29")

    def opt_number(self, key: str) -> float | None:
        if key not in self.data:
            return None
        value = self.data[key]
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise self.error(key, f"must be a finite number, not {_kind(value)}")
        if not math.isfinite(value):
            raise self.error(key, f"must be a finite number, not {value}")
        return float(value)

    def positive(self, key: str) -> float:
        value = self.opt_number(key)
        if value is None:
            raise self.error(key, "is required")
        if value <= 0:
            raise self.error(key, f"must be above 0, not {value:g}")
        return value

    def number_or_zero(self, key: str) -> float:
        number = None if self.data.get(key) is None else self.opt_number(key)
        return 0.0 if number is None else number

    def count_or_zero(self, key: str) -> int:
        return 0 if self.data.get(key) is None else self.integer(key)

    def opt_count(self, key: str) -> int | None:
        value = self.opt_integer(key)
        if value is not None and value < 1:
            raise self.error(key, f"must be 1 or more, not {value}")
        return value

    def required(self, key: str) -> object:
        if key not in self.data:
            raise self.error(key, "is required")
        return self.data[key]

    def table(self, key: str) -> _Object:
        return _Object.of(self.required(key), self.path, self.name(key))

    def opt_table(self, key: str) -> _Object | None:
        return None if key not in self.data else self.table(key)

    def objects[T](self, key: str, parse: Callable[[_Object], T]) -> tuple[T, ...]:
        values = self.required(key)
        if not isinstance(values, list):
            raise self.error(key, f"must be a list, not {_kind(values)}")
        return tuple(
            parse(_Object.of(value, self.path, f"{self.name(key)}[{index}]")) for index, value in enumerate(values)
        )


def _string(value: object, obj: _Object, key: str, *, nonempty: bool) -> str:
    if not isinstance(value, str):
        raise obj.error(key, f"must be a string, not {_kind(value)}")
    if nonempty and not value:
        raise obj.error(key, "must not be empty")
    return value


def _kind(value: object) -> str:
    match value:
        case None:
            return "null"
        case bool():
            return "a boolean"
        case int() | float():
            return "a number"
        case str():
            return "a string"
        case list():
            return "a list"
        case dict():
            return "an object"
        case datetime():
            return "a date-time"
        case _:
            return f"a {type(value).__name__}"
