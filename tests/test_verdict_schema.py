"""`schema/verdict.v1.json`, the matcher's output contract: it ships in the package, stays within what Claude Code's
`--json-schema` accepts, and accepts and refuses exactly what `parse_verdict` does, so the two cannot drift apart."""

import json
from collections.abc import Callable, Iterator
from importlib import resources
from pathlib import PurePath
from typing import Any

import pytest
from jsonschema import Draft7Validator

from replay_bench.domain import parse

type Load = Callable[[str], dict[str, Any]]
type Plant = Callable[[dict[str, Any]], object]

SCHEMA: dict[str, Any] = json.loads(
    resources.files("replay_bench").joinpath("schema", "verdict.v1.json").read_text(encoding="utf-8")
)


def walk(node: object) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)


def test_the_schema_stays_within_what_claude_code_accepts() -> None:
    # Probed on Claude Code 2.1.326: it refuses a draft 2020-12 schema outright, and a value keyed by
    # `patternProperties` failed every structured-output retry.
    Draft7Validator.check_schema(SCHEMA)
    assert SCHEMA["$schema"] == "http://json-schema.org/draft-07/schema#"
    assert [node for node in walk(SCHEMA) if "patternProperties" in node] == []


def test_the_schema_holds_nothing_meant_only_for_maintainers() -> None:
    # `--json-schema` takes the schema inline, and the model reads all of it: probed on Claude Code 2.1.326, haiku
    # answered with a word written only in the schema's `$comment`. Every word in the schema is matcher prompt, so the
    # reasons for its shape live in this file.
    assert [node for node in walk(SCHEMA) if "$comment" in node] == []


def x_side(verdict: dict[str, Any]) -> dict[str, Any]:
    return verdict["sides"][0]


ACCEPTED: dict[str, Plant] = {
    "as written": lambda v: None,
    "version 1": lambda v: v.update(schema_version=1),
    "version 1.0": lambda v: v.update(schema_version=1.0),
    "no sides": lambda v: v.update(sides=[]),
    "empty note and why": lambda v: x_side(v)["extra"][0].update(note="", why=""),
}

REFUSED: dict[str, Plant] = {
    "version 2": lambda v: v.update(schema_version=2),
    "version 0": lambda v: v.update(schema_version=0),
    "version true": lambda v: v.update(schema_version=True),
    "version string": lambda v: v.update(schema_version="1"),
    "no sides key": lambda v: v.pop("sides"),
    "sides an object": lambda v: v.update(sides={"X": x_side(v)}),
    "unknown top-level key": lambda v: v.update(by="matcher-a"),
    "side lower case": lambda v: x_side(v).update(side="x"),
    "side two letters": lambda v: x_side(v).update(side="XY"),
    "side and a newline": lambda v: x_side(v).update(side="X\n"),
    "side missing": lambda v: x_side(v).pop("side"),
    "side unknown key": lambda v: x_side(v).update(run="gpt-1"),
    "side without extra": lambda v: x_side(v).pop("extra"),
    "grade unknown verdict": lambda v: x_side(v)["defects"][0].update(verdict="maybe"),
    "grade empty id": lambda v: x_side(v)["defects"][0].update(id=""),
    "grade empty cite": lambda v: x_side(v)["defects"][0].update(findings=[""]),
    "grade number cite": lambda v: x_side(v)["defects"][0].update(findings=["F1", 1]),
    "grade without note": lambda v: x_side(v)["defects"][0].pop("note"),
    "grade null note": lambda v: x_side(v)["defects"][0].update(note=None),
    "grade unknown key": lambda v: x_side(v)["defects"][0].update(severity="high"),
    "extra unknown assessment": lambda v: x_side(v)["extra"][0].update(assessment="real"),
    "extra empty finding": lambda v: x_side(v)["extra"][0].update(finding=""),
    "extra without why": lambda v: x_side(v)["extra"][0].pop("why"),
    "extra unknown key": lambda v: x_side(v)["extra"][0].update(severity="low"),
}


def parses(verdict: dict[str, Any]) -> bool:
    try:
        parse.parse_verdict(verdict, PurePath("verdict.json"))
    except parse.FormatError:
        return False
    return True


@pytest.mark.parametrize(
    ("plant", "valid"),
    [(plant, True) for plant in ACCEPTED.values()] + [(plant, False) for plant in REFUSED.values()],
    ids=[*ACCEPTED, *REFUSED],
)
def test_the_schema_and_parse_verdict_agree(document: Load, plant: Plant, valid: bool) -> None:
    verdict = document("verdict.json")
    plant(verdict)

    assert (Draft7Validator(SCHEMA).is_valid(verdict), parses(verdict)) == (valid, valid)
