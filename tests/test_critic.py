"""The critic's brief is what omh printed, then the one line that asks for the payload in the reply; a brief that would
name a field root is refused; its reply reads into findings."""

import json
from pathlib import PurePath

import pytest

from replay_bench import config
from replay_bench.domain import model, parse
from replay_bench.roles import critic

from support import Load

SCHEMA: dict[str, model.JsonValue] = {"type": "object", "required": ["defects"]}


def render(document: Load, message: str) -> str:
    item = parse.parse_item(document("item.first-set.json"), PurePath("item.json"))
    role = critic.Critic({item.key: model.CriticBrief(message=message, schema=SCHEMA)})
    refused = ("/srv/field/workspace", config.CORPORA)
    return role.render(item, "critic-brief", PurePath("/work"), synced=False, roots=[], temp_dirs=[], refused=refused)


def test_the_brief_is_omhs_message_then_the_ask_for_its_payload_in_the_reply(document: Load) -> None:
    assert render(document, "You are the Critic.\n") == (
        "You are the Critic.\n\nThis session has no `submit` tool. End your reply with the payload you would submit, "
        "as one fenced ```json block, and write nothing after it. The payload's JSON Schema:\n\n"
        '{"type": "object", "required": ["defects"]}\n'
    )


def test_a_brief_that_would_name_a_field_path_is_refused(document: Load) -> None:
    with pytest.raises(critic.BriefError, match="its critic-brief brief would name /srv/field/workspace"):
        render(document, "See /srv/field/workspace/widgets/parse.py.")


def defect(**fields: object) -> dict[str, object]:
    return {"path": "a.py", "line": 3, "severity": "blocking", "why": "It loses a line."} | fields


def block(payload: object) -> str:
    return f"```json\n{json.dumps(payload)}\n```"


def test_the_last_payload_in_a_reply_is_its_findings_with_the_critics_severities_as_a_findings() -> None:
    entries = [defect(), "x", defect(severity="minor", line=0), defect(severity="high")]
    reply = f"A draft:\n{block({'defects': []})}\nFinal:\n{block({'defects': entries})}"

    assert critic.Critic({}).parse(reply) == (
        model.Finding(id="F1", statement="It loses a line.", where=("a.py:3",), severity="high"),
        model.Finding(id="F3", statement="It loses a line.", where=("a.py",), severity="low"),
        model.Finding(id="F4", statement="It loses a line.", where=("a.py:3",), severity=None),
    )


def test_a_payload_with_no_defects_is_a_reply_with_no_findings() -> None:
    assert critic.Critic({}).parse(block({"defects": []})) == ()


@pytest.mark.parametrize(
    "reply",
    ["No payload at all.", "```json\n{not json}\n```", block([defect()]), block({"defects": "none"}), block({})],
    ids=["none", "invalid", "list", "defects-not-a-list", "no-defects"],
)
def test_a_reply_with_no_payload_holds_no_findings(reply: str) -> None:
    assert critic.Critic({}).parse(reply) is None
