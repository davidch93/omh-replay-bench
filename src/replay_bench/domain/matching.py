"""Two matchers' verdicts on a round's bundles compared grade by grade, their disputes settled, and the grades a round
applies to each run's reply.

A round's grade on a defect is final only where its two matchers agree, or a settlement has decided between them. A
settlement keeps one of the two grades, never a third: the grade it keeps comes with the findings that matcher cited
for it, so the applied grades still account for every finding as a single matcher's do.

Every function here reads only verdicts that passed `checks.check_verdict` against their bundle, and `taken` holds
the grades it blinds to that check.
"""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from replay_bench.domain.checks import Problem, check_verdict
from replay_bench.domain.model import (
    GRADES,
    Bundle,
    BundleSide,
    Extra,
    Grade,
    GradedDefect,
    Match,
    SettledBy,
    Settlement,
    SideMatch,
    Spot,
    Verdict,
)

UNASSESSED_WHY = (
    "no matcher listed this finding as an extra: the grade that cited it lost a dispute, and the grade that won it "
    "cites another"
)


@dataclass(frozen=True, slots=True, kw_only=True)
class Compared:
    """One defect on one side, as both matchers of a pair graded it."""

    key: str
    side: str
    defect: str
    grades: tuple[Grade, Grade]

    @property
    def spot(self) -> Spot:
        return self.key, self.side, self.defect

    @property
    def agreed(self) -> bool:
        return self.grades[0] == self.grades[1]

    @property
    def hit_agreed(self) -> bool:
        """Both call it a hit, or both call it something less."""
        return (self.grades[0] == "hit") == (self.grades[1] == "hit")


@dataclass(frozen=True, slots=True, kw_only=True)
class Agreement:
    """How far two matchers agree, over the bundles both graded."""

    matchers: tuple[str, str]
    bundles: int
    compared: tuple[Compared, ...]

    @property
    def agreed(self) -> int:
        return sum(entry.agreed for entry in self.compared)

    @property
    def hit_agreed(self) -> int:
        """Grades both call a hit, or both call something less: the split a recall counts."""
        return sum(entry.hit_agreed for entry in self.compared)

    @property
    def hit_disputes(self) -> tuple[Compared, ...]:
        """Grades one calls a hit and the other something less: the disputes a recall moves on."""
        return tuple(entry for entry in self.compared if not entry.hit_agreed)

    @property
    def confusion(self) -> Mapping[tuple[Grade, Grade], int]:
        """By the first matcher's grade and the second's, every pair of grades, held or not."""
        held = Counter(entry.grades for entry in self.compared)
        return {(first, second): held[first, second] for first in GRADES for second in GRADES}

    @property
    def disputes(self) -> tuple[Compared, ...]:
        return tuple(entry for entry in self.compared if not entry.agreed)


def agreement(
    matchers: tuple[str, str],
    bundles: Mapping[str, Bundle],
    first: Mapping[str, Verdict],
    second: Mapping[str, Verdict],
) -> Agreement:
    """`first`'s and `second`'s grades compared, defect by defect and side by side, in each bundle both graded, in the
    bundles' order."""
    compared: list[Compared] = []
    both = [key for key in bundles if key in first and key in second]
    for key in both:
        ours, theirs = grades_of(first[key]), grades_of(second[key])
        compared += [
            Compared(
                key=key,
                side=side.side,
                defect=defect.id,
                grades=(ours[side.side, defect.id], theirs[side.side, defect.id]),
            )
            for side in bundles[key].sides
            for defect in bundles[key].defects
        ]
    return Agreement(matchers=matchers, bundles=len(both), compared=tuple(compared))


def settle_by_matcher(
    disputes: Iterable[Compared], verdicts: Mapping[str, Verdict], by: str
) -> tuple[list[Settlement], list[Compared]]:
    """Settle each of `disputes` where matcher `by`'s verdict on its bundle gives one of the two disputed grades, with
    that grade and its note. The rest stay disputed: `by` gave a third grade, or holds no verdict on the bundle."""
    settled: list[Settlement] = []
    left: list[Compared] = []
    for dispute in disputes:
        verdict = verdicts.get(dispute.key)
        graded = _entries(verdict).get((dispute.side, dispute.defect)) if verdict is not None else None
        if graded is None or graded.verdict not in dispute.grades:
            left.append(dispute)
        else:
            settled.append(settle(dispute, graded.verdict, by=by, settled_by="matcher", why=graded.note))
    return settled, left


def settle(dispute: Compared, final: Grade, *, by: str, settled_by: SettledBy, why: str) -> Settlement:
    """`dispute` settled with `final`. Raises ValueError for a grade neither matcher gave: a settlement decides between
    the two."""
    if final not in dispute.grades:
        first, second = dispute.grades
        raise ValueError(f"{final} is neither of the disputed grades, {first} and {second}")
    return Settlement(
        key=dispute.key,
        side=dispute.side,
        defect=dispute.defect,
        grades=dispute.grades,
        final=final,
        by=by,
        settled_by=settled_by,
        why=why,
    )


def stale(settlements: Iterable[Settlement], disputes: Iterable[Compared]) -> list[Problem]:
    """Each settlement that no longer settles a dispute as it stands: the two grades now agree, or one changed. Its
    spot is graded by the verdicts as they are, never by the settlement."""
    current = {dispute.spot: dispute.grades for dispute in disputes}
    problems: list[Problem] = []
    for settlement in settlements:
        spot = (settlement.key, settlement.side, settlement.defect)
        now = current.get(spot)
        if now != settlement.grades:
            was = " and ".join(settlement.grades)
            now_text = f"grade {' and '.join(now)}" if now else "agree"
            detail = f"settled between {was}, but the matchers now {now_text}; bench match adjudicate drops it"
            problems.append(Problem(rule="settlement-stale", where=" ".join(spot), detail=detail))
    return problems


def unsettled(disputes: Iterable[Compared], settlements: Iterable[Settlement]) -> list[Compared]:
    settled = {(entry.key, entry.side, entry.defect): entry.grades for entry in settlements}
    return [dispute for dispute in disputes if settled.get(dispute.spot) != dispute.grades]


def final_match(side: BundleSide, first: Match, second: Match, finals: Mapping[str, Grade]) -> Match:
    """The grades a round applies to one side: the first matcher's, but on each defect `finals` names the second
    matcher's where its grade is the one kept, citing what it cited. A finding the kept grades then leave uncited is an
    extra: as the first matcher assessed it, or else the second, or else unassessed.

    Raises ValueError for a kept grade neither matcher gave.
    """
    ours, theirs = {grade.id: grade for grade in first.defects}, {grade.id: grade for grade in second.defects}
    defects = tuple(_kept(ours[defect_id], theirs[defect_id], finals.get(defect_id)) for defect_id in ours)
    if side.findings is None:
        return Match(defects=defects, extra=first.extra)
    cited = {finding for grade in defects if grade.verdict != "miss" for finding in grade.findings}
    assessed = {extra.finding: extra for extra in (*second.extra, *first.extra)}  # the first matcher's wins
    extra = tuple(
        assessed.get(finding.id) or Extra(finding=finding.id, note="", assessment="unclear", why=UNASSESSED_WHY)
        for finding in side.findings
        if finding.id not in cited
    )
    return Match(defects=defects, extra=extra)


def taken(
    bundles: Mapping[str, Bundle], sides: Mapping[str, Mapping[str, str]], grades: Mapping[str, Mapping[str, Match]]
) -> tuple[dict[str, Verdict], list[Problem]]:
    """Another round's `grades`, by run and item key, blinded back onto `bundles` through their `sides`: a verdict
    on each bundle whose every side that round graded, and that passes `checks.check_verdict`. Each bundle left out
    has its problems, named as `checks.check_verdicts` names them. `sides` fits `bundles`, as
    `checks.check_assignment` holds it to."""
    verdicts: dict[str, Verdict] = {}
    problems: list[Problem] = []
    for key, bundle in bundles.items():
        found = [(side.side, grades.get(sides[key][side.side], {}).get(key)) for side in bundle.sides]
        if ungraded := [side for side, match in found if match is None]:
            detail = f"the round taken from grades no reply on side {', '.join(ungraded)}"
            problems.append(Problem(rule="verdict-missing", where=key, detail=detail))
            continue
        verdict = Verdict(sides=tuple(SideMatch(side=side, match=match) for side, match in found if match))
        if failed := check_verdict(bundle, verdict):
            problems += [
                Problem(rule=entry.rule, where=f"{key} {entry.where}", detail=entry.detail) for entry in failed
            ]
        else:
            verdicts[key] = verdict
    return verdicts, problems


def side_match(verdict: Verdict, side: str) -> Match:
    """One side's grades in `verdict`, which grades it once."""
    return next(entry.match for entry in verdict.sides if entry.side == side)


def finals_by_side(
    disputes: Sequence[Compared], settlements: Iterable[Settlement]
) -> Mapping[tuple[str, str], Mapping[str, Grade]]:
    """By item key and side, the grade each settlement keeps on a defect it settles as the dispute stands."""
    current = {dispute.spot: dispute.grades for dispute in disputes}
    finals: dict[tuple[str, str], dict[str, Grade]] = {}
    for entry in settlements:
        if current.get((entry.key, entry.side, entry.defect)) == entry.grades:
            finals.setdefault((entry.key, entry.side), {})[entry.defect] = entry.final
    return finals


def grades_of(verdict: Verdict) -> dict[tuple[str, str], Grade]:
    """`verdict`'s grades, by side and defect id."""
    return {spot: graded.verdict for spot, graded in _entries(verdict).items()}


def _kept(ours: GradedDefect, theirs: GradedDefect, final: Grade | None) -> GradedDefect:
    if final is None or final == ours.verdict:
        return ours
    if final == theirs.verdict:
        return theirs
    raise ValueError(f"{ours.id}: {final} is neither matcher's grade, {ours.verdict} and {theirs.verdict}")


def _entries(verdict: Verdict) -> dict[tuple[str, str], GradedDefect]:
    return {(entry.side, graded.id): graded for entry in verdict.sides for graded in entry.match.defects}
