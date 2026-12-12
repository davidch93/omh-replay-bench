"""`domain.blinding`: sides dealt from a seed, and a scrub that leaves no run's name or checkout in a bundle while it
keeps the rest of the text as it was."""

import pytest

from replay_bench.domain import blinding, parse
from replay_bench.domain.model import Finding, Findings

from support import FIXTURES, Load

LABELS = FIXTURES / "labels.json"


def test_one_seed_deals_the_same_sides_and_another_seed_deals_others() -> None:
    runs = {f"widgets-{number}": ["run-a", "run-b", "run-c"] for number in range(20)}

    dealt = blinding.assign(runs, 7)

    assert dealt == blinding.assign(runs, 7)
    assert dealt.sides != blinding.assign(runs, 8).sides
    assert {tuple(sides) for sides in dealt.sides.values()} == {("X", "Y", "Z")}
    assert {tuple(sorted(sides.values())) for sides in dealt.sides.values()} == {("run-a", "run-b", "run-c")}
    assert len({tuple(sides.values()) for sides in dealt.sides.values()}) > 1


def test_an_item_with_no_run_gets_no_sides() -> None:
    assert blinding.assign({"widgets-1": [], "widgets-2": ["run-a"]}, 1).sides == {"widgets-2": {"X": "run-a"}}


@pytest.mark.parametrize(
    ("text", "scrubbed"),
    [
        ("gpt-1 found it", "<redacted> found it"),
        ("as GPT-1 said.", "as <redacted> said."),
        ("gpt-10 and my-gpt-1 differ", "gpt-10 and my-gpt-1 differ"),
        ("served by example-gateway/model-large#high", "served by <redacted>"),
        ("/srv/hosts/h/work/gpt-1/widgets-12/src/a.py:4", "<repo>/src/a.py:4"),
        ("/private/tmp/k/work/anything/widgets-12 and widgets-12", "<repo> and widgets-12"),
        ("/srv/work/gpt-1/widgets-120/a.py", "/srv/work/<redacted>/widgets-120/a.py"),
    ],
)
def test_a_scrub_replaces_each_name_where_it_stands_whole_and_each_checkout_root(text: str, scrubbed: str) -> None:
    scrub = blinding.scrub_for(["gpt-1", "example-gateway/model-large#high", "model-large", ""])

    assert scrub(text, "widgets-12") == scrubbed


def test_a_bundle_holds_every_labelled_defect_and_each_sides_reply_scrubbed(document: Load) -> None:
    labels = parse.parse_labels(document("labels.json"), LABELS)
    found = Findings(
        outcome="ok", findings=(Finding(id="F1", statement="gpt-1 saw it", where=("/w/work/gpt-1/widgets-12/a",)),)
    )
    raw = Findings(outcome="unparsed", findings=None, raw="gpt-1 wrote prose")

    bundle = blinding.bundle("widgets-12", labels, {"X": found, "Y": raw}, blinding.scrub_for(["gpt-1"]))

    assert [defect.id for defect in bundle.defects] == [defect.id for defect in labels.defects]
    x, y = bundle.sides
    assert (x.side, x.findings, x.note) == (
        "X",
        (Finding(id="F1", statement="<redacted> saw it", where=("<repo>/a",)),),
        "",
    )
    assert (y.side, y.findings, y.raw, y.note) == ("Y", None, "<redacted> wrote prose", blinding.RAW_NOTE)
