"""`domain.matching`: two matchers compared grade by grade, their disputes settled only between their two grades, and
the grades a round applies, which still account for every finding as one matcher's do."""

import itertools

import pytest

from replay_bench.domain import checks, matching
from replay_bench.domain.model import (
    GRADES,
    Assessment,
    Bundle,
    BundleDefect,
    BundleSide,
    Extra,
    Finding,
    Grade,
    GradedDefect,
    Match,
    SideMatch,
    Verdict,
)

PAIR = ("m1", "m2")
DEFECTS = ("D1", "D2")
SIDE = BundleSide(
    side="X", findings=(Finding(id="F1", statement="", where=()), Finding(id="F2", statement="", where=()))
)


def bundle(key: str = "widgets-1", sides: tuple[BundleSide, ...] = (SIDE,)) -> Bundle:
    defects = tuple(
        BundleDefect(id=defect, statement="", where=(), class_="behaviour", severity="low", evidence="")
        for defect in DEFECTS
    )
    return Bundle(key=key, defects=defects, sides=sides)


def match(grades: dict[str, Grade], cites: dict[str, str] | None = None, assessed: Assessment = "unclear") -> Match:
    """On side `SIDE`: each defect graded as `grades` says, a hit or partial citing its finding in `cites` (F1 by
    default), and every finding no grade cites an extra."""
    cited = {defect: (cites or {}).get(defect, "F1") for defect, grade in grades.items() if grade != "miss"}
    defects = tuple(
        GradedDefect(id=defect, verdict=grade, findings=(cited[defect],) if defect in cited else (), note=defect)
        for defect, grade in grades.items()
    )
    extra = tuple(
        Extra(finding=finding.id, note="", assessment=assessed, why=assessed)
        for finding in SIDE.findings or ()
        if finding.id not in cited.values()
    )
    return Match(defects=defects, extra=extra)


def verdict(found: Match) -> Verdict:
    return Verdict(sides=(SideMatch(side="X", match=found),))


def test_agreement_counts_grades_hits_and_every_pair_of_grades() -> None:
    first = {"widgets-1": verdict(match({"D1": "hit", "D2": "miss"}))}
    second = {"widgets-1": verdict(match({"D1": "partial", "D2": "miss"}))}

    found = matching.agreement(PAIR, {"widgets-1": bundle()}, first, second)

    assert (found.bundles, len(found.compared), found.agreed, found.hit_agreed) == (1, 2, 1, 1)
    assert {pair: n for pair, n in found.confusion.items() if n} == {("hit", "partial"): 1, ("miss", "miss"): 1}
    assert len(found.confusion) == len(GRADES) ** 2
    assert [dispute.spot for dispute in found.disputes] == [("widgets-1", "X", "D1")]


def test_agreement_reads_only_the_bundles_both_matchers_graded() -> None:
    graded = {"widgets-1": verdict(match({"D1": "hit", "D2": "hit"}))}
    bundles = {"widgets-1": bundle(), "widgets-2": bundle("widgets-2")}

    found = matching.agreement(PAIR, bundles, graded, {**graded, "widgets-2": graded["widgets-1"]})

    assert (found.bundles, len(found.compared)) == (1, 2)


def test_a_third_matcher_settles_a_dispute_only_with_one_of_its_two_grades() -> None:
    disputes = [
        matching.Compared(key="widgets-1", side="X", defect="D1", grades=("hit", "partial")),
        matching.Compared(key="widgets-1", side="X", defect="D2", grades=("hit", "miss")),
    ]
    third = {"widgets-1": verdict(match({"D1": "partial", "D2": "partial"}))}

    settled, left = matching.settle_by_matcher(disputes, third, by="m3")

    assert [(entry.defect, entry.final, entry.by, entry.settled_by, entry.why) for entry in settled] == [
        ("D1", "partial", "m3", "matcher", "D1")
    ]
    assert [dispute.defect for dispute in left] == ["D2"]


def test_a_settlement_keeps_one_of_the_two_grades_and_no_third() -> None:
    dispute = matching.Compared(key="widgets-1", side="X", defect="D1", grades=("hit", "miss"))

    with pytest.raises(ValueError, match="neither of the disputed grades"):
        matching.settle(dispute, "partial", by="maintainer", settled_by="call", why="")


def test_a_settlement_of_a_dispute_that_changed_or_ended_is_stale() -> None:
    now = matching.Compared(key="widgets-1", side="X", defect="D1", grades=("hit", "miss"))
    changed = matching.settle(
        matching.Compared(key="widgets-1", side="X", defect="D1", grades=("hit", "partial")),
        "hit",
        by="maintainer",
        settled_by="call",
        why="",
    )
    ended = matching.settle(
        matching.Compared(key="widgets-1", side="X", defect="D2", grades=("hit", "partial")),
        "hit",
        by="maintainer",
        settled_by="call",
        why="",
    )

    problems = matching.stale([changed, ended], [now])

    assert [(problem.rule, problem.where) for problem in problems] == [
        ("settlement-stale", "widgets-1 X D1"),
        ("settlement-stale", "widgets-1 X D2"),
    ]
    assert [dispute.spot for dispute in matching.unsettled([now], [changed])] == [now.spot]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (dict(zip(DEFECTS, ours, strict=True)), dict(zip(DEFECTS, theirs, strict=True)))
        for ours in itertools.product(GRADES, repeat=2)
        for theirs in itertools.product(GRADES, repeat=2)
    ],
)
def test_applied_grades_account_for_every_finding_whichever_grade_each_dispute_keeps(
    first: dict[str, Grade], second: dict[str, Grade]
) -> None:
    ours = match(first, assessed="likely-real")
    theirs = match(second, cites={"D1": "F2", "D2": "F2"}, assessed="doubtful")
    disputed = [defect for defect in DEFECTS if first[defect] != second[defect]]

    for kept in itertools.product((0, 1), repeat=len(disputed)):
        finals = {defect: (first, second)[pick][defect] for defect, pick in zip(disputed, kept, strict=True)}
        applied = matching.final_match(SIDE, ours, theirs, finals)

        assert checks.check_match(DEFECTS, SIDE.findings, applied, "X") == []
        assert {grade.id: grade.verdict for grade in applied.defects} == first | finals


def test_an_extra_keeps_the_first_matchers_assessment_then_the_seconds_then_none() -> None:
    ours = match({"D1": "hit", "D2": "miss"}, assessed="likely-real")
    theirs = match({"D1": "miss", "D2": "hit"}, cites={"D2": "F2"}, assessed="doubtful")

    kept_second = matching.final_match(SIDE, ours, theirs, {"D1": "miss", "D2": "hit"})
    kept_first = matching.final_match(SIDE, ours, theirs, {})

    assert [(extra.finding, extra.assessment) for extra in kept_second.extra] == [("F1", "doubtful")]
    assert [(extra.finding, extra.assessment) for extra in kept_first.extra] == [("F2", "likely-real")]


def test_a_finding_both_matchers_list_as_an_extra_keeps_the_first_matchers_assessment() -> None:
    ours = match({"D1": "hit", "D2": "miss"}, assessed="likely-real")
    theirs = match({"D1": "hit", "D2": "miss"}, assessed="doubtful")

    applied = matching.final_match(SIDE, ours, theirs, {})

    assert [(extra.finding, extra.assessment) for extra in applied.extra] == [("F2", "likely-real")]


def test_a_finding_neither_matcher_listed_as_an_extra_is_listed_unassessed() -> None:
    ours = match({"D1": "hit", "D2": "hit"}, cites={"D2": "F2"})
    theirs = match({"D1": "hit", "D2": "miss"}, cites={"D1": "F2"})

    applied = matching.final_match(SIDE, ours, theirs, {"D2": "miss"})

    assert [(extra.finding, extra.assessment, extra.why) for extra in applied.extra] == [
        ("F2", "unclear", matching.UNASSESSED_WHY)
    ]
