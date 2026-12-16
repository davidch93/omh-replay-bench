"""The checks a parse cannot make: whether a verdict grades the bundle it answers, completely and once, whether a
round's matchers have graded its bundles, whether a set's files agree with each other, whether a round's grades
cover a run's items, and whether a person has called every grade a calibration drew.

A check returns every problem it finds, in its input's order, so a whole round or set can be listed at once and a
matcher asked to regrade just the items named. A value outside its closed set never reaches here: the parser refuses
it.
"""

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from replay_bench.domain.model import (
    SCORED_OUTCOMES,
    Bundle,
    Calibration,
    Calls,
    Finding,
    Findings,
    Item,
    LabelSet,
    Match,
    Spot,
    SpotCall,
    Verdict,
)
from replay_bench.domain.policy import fixer

OID = re.compile(r"\b[0-9a-f]{7,64}\b")
"""A commit id in prose, full or abbreviated as git abbreviates one."""

type Rule = Literal[
    "side-missing",
    "side-unknown",
    "side-graded-twice",
    "defect-ungraded",
    "defect-graded-twice",
    "defect-unknown",
    "finding-unknown",
    "finding-unaccounted",
    "finding-cited-and-extra",
    "finding-extra-twice",
    "hit-cites-nothing",
    "miss-cites-findings",
    "unreadable",
    "key-mismatch",
    "fixer-unknown",
    "fix-in-ask",
    "fix-in-head",
    "call-unknown",
    "repo-missing",
    "commit-missing",
    "key-in-two-sets",
    "findings-missing",
    "match-missing",
    "match-unscored",
    "opencode-version",
    "config-differs",
    "omh-missing",
    "omh-failed",
    "omh-differs",
    "plugin-loaded",
    "agent-missing",
    "model-differs",
    "facts-differ",
    "brief-differs",
    "brief-unrenderable",
    "brief-unserved",
    "verdict-missing",
    "verdict-unbundled",
    "settlement-stale",
    "assignment-differs",
    "spot-unbundled",
    "call-missing",
    "call-undrawn",
    "why-missing",
]


@dataclass(frozen=True, slots=True, kw_only=True)
class Problem:
    """One broken rule. In a verdict `where` names the side, and the defect or finding on it: `X`, `X D2`, `X F3`. In
    a set it names the item, and the defect in it, or a file by its path in the set: `<key>`, `<key> D2`,
    `items/<key>/labels.json`. In a run or a round it names the item, and the defect or finding in its grades, or a
    file by its name in the run or the round's grades: `<key>`, `<key> D2`, `<key> F3`, `<key>.findings.json`. Of a
    round's verdicts and settlements it names the item, and the side and the defect or finding on it: `<key>`,
    `<key> X D2`. On a host it names the host."""

    rule: Rule
    where: str
    detail: str

    def __str__(self) -> str:
        return f"{self.where}: {self.rule}: {self.detail}"


def check_verdict(bundle: Bundle, verdict: Verdict) -> list[Problem]:
    """Every problem with `verdict` as the grading of `bundle`. Empty when the verdict grades each side once, each
    defect once per side, and accounts for each finding a side holds exactly once: cited by a hit or a partial, or
    listed once as an extra. A side graded twice is reported, and its grades are not read further."""
    graded = Counter(entry.side for entry in verdict.sides)
    matches = {entry.side: entry.match for entry in verdict.sides}
    problems: list[Problem] = []
    for side in bundle.sides:
        if not (count := graded[side.side]):
            problems.append(Problem(rule="side-missing", where=side.side, detail="the verdict does not grade it"))
        elif count > 1:
            problems.append(Problem(rule="side-graded-twice", where=side.side, detail=f"graded {count} times"))
        else:
            problems += check_match(
                [defect.id for defect in bundle.defects], side.findings, matches[side.side], side.side
            )
    held = {side.side for side in bundle.sides}
    problems += [
        Problem(rule="side-unknown", where=name, detail="graded, but the bundle holds no such side")
        for name in graded
        if name not in held
    ]
    return problems


def check_verdicts(bundles: Mapping[str, Bundle], verdicts: Mapping[str, Verdict], *, required: bool) -> list[Problem]:
    """Every problem with one matcher's `verdicts` on a round's `bundles`, by item key: each verdict's problems as
    `check_verdict` finds them, a verdict on an item the round holds no bundle of, and, where the matcher is one the
    round's grades rest on, each bundle it has not graded."""
    problems: list[Problem] = []
    for key, verdict in verdicts.items():
        if key not in bundles:
            problems.append(Problem(rule="verdict-unbundled", where=key, detail="the round holds no bundle of it"))
        else:
            problems += [
                Problem(rule=found.rule, where=f"{key} {found.where}", detail=found.detail)
                for found in check_verdict(bundles[key], verdict)
            ]
    if required:
        problems += [
            Problem(rule="verdict-missing", where=key, detail="not graded yet")
            for key in bundles
            if key not in verdicts
        ]
    return problems


def check_assignment(
    bundles: Mapping[str, Bundle], sides: Mapping[str, Mapping[str, str]], runs: Sequence[str]
) -> list[Problem]:
    """Every way the round's blinding assignment does not fit its bundles: an item with other sides than its bundle's,
    or a side assigned to a run the round does not grade. Grades applied through such an assignment would land on
    another run's reply."""
    problems = [
        Problem(rule="assignment-differs", where=key, detail="the assignment holds no sides for it")
        for key in bundles
        if key not in sides
    ]
    for key, assigned in sides.items():
        if key not in bundles:
            problems.append(
                Problem(rule="assignment-differs", where=key, detail="assigned, but the round holds no bundle")
            )
            continue
        held = sorted(side.side for side in bundles[key].sides)
        if sorted(assigned) != held:
            detail = f"assigns sides {', '.join(sorted(assigned))}; the bundle holds {', '.join(held)}"
            problems.append(Problem(rule="assignment-differs", where=key, detail=detail))
        problems += [
            Problem(
                rule="assignment-differs", where=f"{key} {side}", detail=f"assigned to {run}, a run the round lacks"
            )
            for side, run in assigned.items()
            if run not in runs
        ]
    return problems


def check_spot_calls(
    calibration: Calibration, calls: Mapping[Spot, SpotCall], bundles: Mapping[str, Bundle]
) -> list[Problem]:
    """Every problem with a person's `calls` on `calibration`'s grades: a drawn grade the round's `bundles` do not
    hold, a drawn grade not yet called, a call that gives no reason, and a call on a grade the calibration did not
    draw. Empty when every drawn grade is called, with a reason, and nothing else is. `where` names the grade as
    `<key> <side> <defect>`."""
    problems: list[Problem] = []
    for spot in calibration.spots:
        where = " ".join(spot)
        if not _bundled(bundles, spot):
            problems.append(
                Problem(rule="spot-unbundled", where=where, detail="drawn, but no bundle of the round holds it")
            )
        if (call := calls.get(spot)) is None or call.grade is None:
            problems.append(Problem(rule="call-missing", where=where, detail="drawn, and not called yet"))
        elif not call.why.strip():
            problems.append(Problem(rule="why-missing", where=where, detail="called, with no reason given"))
    drawn = set(calibration.spots)
    problems += [
        Problem(rule="call-undrawn", where=" ".join(spot), detail="called, but the calibration did not draw it")
        for spot in calls
        if spot not in drawn
    ]
    return problems


def _bundled(bundles: Mapping[str, Bundle], spot: Spot) -> bool:
    key, side, defect = spot
    bundle = bundles.get(key)
    return (
        bundle is not None
        and any(held.side == side for held in bundle.sides)
        and any(held.id == defect for held in bundle.defects)
    )


def check_match(
    defect_ids: Sequence[str], findings: tuple[Finding, ...] | None, match: Match, at: str
) -> list[Problem]:
    """Every problem with `match` as the grades of one reply: each of `defect_ids`, the key's, graded once, and each of
    `findings` accounted for once, cited by a hit or a partial or listed once as an extra. `findings` is None for a
    reply with no parseable findings, which is matched against its prose. `at` names the reply in each problem's
    `where`: a verdict's side, or a run's item key."""

    def problem(rule: Rule, thing: str, detail: str) -> Problem:
        return Problem(rule=rule, where=f"{at} {thing}", detail=detail)

    key = set(defect_ids)
    grades = Counter(grade.id for grade in match.defects)
    problems: list[Problem] = []
    for defect_id in defect_ids:
        if not grades[defect_id]:
            problems.append(problem("defect-ungraded", defect_id, "the key holds it and no grade names it"))
        elif grades[defect_id] > 1:
            problems.append(problem("defect-graded-twice", defect_id, f"graded {grades[defect_id]} times"))
    problems += [
        problem("defect-unknown", defect_id, "graded, but the key holds no such defect")
        for defect_id in grades
        if defect_id not in key
    ]
    if findings is None:
        return problems  # no ids to cite

    held = [finding.id for finding in findings]
    reached = [grade for grade in match.defects if grade.verdict != "miss"]
    cited = dict.fromkeys(finding_id for grade in reached for finding_id in grade.findings)
    extras = Counter(extra.finding for extra in match.extra)
    problems += [
        problem("hit-cites-nothing", grade.id, f"a {grade.verdict} must cite the finding that reaches it")
        for grade in reached
        if not grade.findings
    ]
    problems += [
        problem("miss-cites-findings", grade.id, "no finding reaches a miss: one that matches no label is an extra")
        for grade in match.defects
        if grade.verdict == "miss" and grade.findings
    ]
    problems += [
        problem("finding-unknown", finding_id, "cited, but the side holds no such finding")
        for finding_id in dict.fromkeys([*cited, *extras])
        if finding_id not in held
    ]
    for finding_id in held:
        if finding_id not in cited and not extras[finding_id]:
            problems.append(problem("finding-unaccounted", finding_id, "neither cited by a grade nor listed as extra"))
        elif finding_id in cited and extras[finding_id]:
            problems.append(problem("finding-cited-and-extra", finding_id, "an extra is a finding no label matches"))
        if extras[finding_id] > 1:
            problems.append(problem("finding-extra-twice", finding_id, f"listed as extra {extras[finding_id]} times"))
    return problems


def check_item(key: str, item: Item, labels: LabelSet) -> list[Problem]:
    """Every problem with the item in directory `key`: a file naming another key; an ask that names a labelled commit,
    which would lead a role to the fixes it is scored on; and a defect whose fixer source the policy cannot know. Its
    `fixed_by` is empty, or an entry names no labelled commit or several. The policy puts such a defect in
    `excluded-fixer` whatever sources it counts, so the score would drop it unseen."""
    problems = [
        Problem(rule="key-mismatch", where=key, detail=f"{file} names {named!r}")
        for file, named in (("item.json", item.key), ("labels.json", labels.key))
        if named != key
    ]
    problems += [
        Problem(rule="fix-in-ask", where=key, detail=f"the ask of quest {quest.id} names the fix {commit.oid}")
        for quest in item.quests
        for named in OID.findall(quest.ask)
        for commit in labels.commits
        if commit.oid.startswith(named)
    ]
    for defect in labels.defects:
        where = f"{key} {defect.id}"
        if not defect.fixed_by:
            problems.append(Problem(rule="fixer-unknown", where=where, detail="fixed_by names no commit"))
        problems += [
            Problem(rule="fixer-unknown", where=where, detail=f"{abbreviation!r} names no labelled commit, or several")
            for abbreviation in defect.fixed_by
            if fixer(labels, abbreviation) is None
        ]
    return problems


def check_calls(calls: Calls, labels: Iterable[LabelSet]) -> list[Problem]:
    """A call on a defect the set's labels do not hold, which would otherwise change no score and say nothing."""
    held = {(labelled.key, defect.id) for labelled in labels for defect in labelled.defects}
    return [
        Problem(rule="call-unknown", where=f"{key} {defect_id}", detail="called, but no label holds this defect")
        for key, defect_id in calls
        if (key, defect_id) not in held
    ]


def check_unique_keys(keys_by_set: Mapping[str, Iterable[str]]) -> list[Problem]:
    """An item key held by two of the sets read together: a run or a score over them could not tell the items apart."""
    first: dict[str, str] = {}
    problems: list[Problem] = []
    for set_id, keys in keys_by_set.items():
        for key in keys:
            if key in first:
                problems.append(Problem(rule="key-in-two-sets", where=key, detail=f"in sets {first[key]} and {set_id}"))
            else:
                first[key] = set_id
    return problems


def check_graded(key: str, labels: LabelSet, findings: Findings | None, match: Match | None) -> list[Problem]:
    """Every problem with item `key` of a run, as one round graded it against `labels`. `findings` is None when the
    run holds no findings for the item, and `match` None when the round holds no grades for it. A scored outcome needs
    grades that fit the key and the findings; any other outcome has nothing to grade, so grades for it are reported,
    since they grade a reply the run no longer holds."""
    if findings is None:
        return [Problem(rule="findings-missing", where=key, detail="the run holds no findings for it")]
    scored = findings.outcome in SCORED_OUTCOMES
    if match is None:
        detail = f"its outcome {findings.outcome!r} is scored, and the round holds no grades for it"
        return [Problem(rule="match-missing", where=key, detail=detail)] if scored else []
    if not scored:
        return [Problem(rule="match-unscored", where=key, detail=f"graded, but {findings.outcome!r} is not scored")]
    return check_match([defect.id for defect in labels.defects], findings.findings, match, key)
