"""`domain.model`: a value built outside the parsers still holds the rules a later reader relies on. The parse tests
build the valid forms, so they are this rule's control."""

from datetime import date

import pytest

from replay_bench.domain import model

FINDING = model.Finding(id="F1", statement="strip() also drops a last line of spaces.", where=("parse.py:41",))


@pytest.mark.parametrize(
    ("outcome", "findings"),
    [("ok", None), ("unparsed", (FINDING,)), ("timeout", ())],
    ids=["ok-without-findings", "unparsed-with-findings", "timeout-with-empty-findings"],
)
def test_findings_that_contradict_their_outcome_cannot_be_built(
    outcome: model.Outcome, findings: tuple[model.Finding, ...] | None
) -> None:
    with pytest.raises(ValueError, match="only an ok item has findings"):
        model.Findings(outcome=outcome, findings=findings)


@pytest.mark.parametrize(
    ("splits", "sample"),
    [((("m1", "r7"),), model.Sample(matchers=("m1", "m2"), size=40, seed=7)), ((), None)],
    ids=["both", "neither"],
)
def test_a_calibration_drawn_both_ways_or_neither_cannot_be_built(
    splits: tuple[tuple[str, str], ...], sample: model.Sample | None
) -> None:
    with pytest.raises(ValueError, match="exactly one"):
        model.Calibration(
            by="maintainer",
            splits=splits,
            sample=sample,
            spots=(("widgets-1", "X", "D1"),),
            drawn=date(2026, 11, 30),
            tool_commit=None,
        )
