"""A run's recall on the sets it is scored on, and two sides of one run or more compared item by item, over items
whose files `checks.check_graded` passed.

`item_score` joins one item's answer key (labels, calls and policy) to its findings and its grades in one round, and
`score` and `compare` read only those joins. A strict score counts the defects `policy.bucket` puts in a
`policy.STRICT` bucket, a lenient one those in a `policy.LENIENT` bucket. Only an item whose outcome is scored has
defects. The others are listed by outcome and left out of every recall, extra and pairing. A score's cost still counts
them, since what they spent was spent.
"""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from replay_bench.domain import stats
from replay_bench.domain.model import (
    ASSESSMENTS,
    DEFECT_CLASSES,
    OUTCOMES,
    RULINGS,
    SCORED_OUTCOMES,
    SEVERITIES,
    Assessment,
    Calls,
    DefectClass,
    Extra,
    Findings,
    Grade,
    LabelSet,
    Match,
    Outcome,
    Policy,
    Ruling,
    Severity,
)
from replay_bench.domain.policy import BUCKETS, LENIENT, STRICT, Bucket, bucket


@dataclass(frozen=True, slots=True, kw_only=True)
class DefectScore:
    """One labelled defect, as one round graded one run's reply."""

    id: str
    class_: DefectClass
    severity: Severity
    bucket: Bucket
    grade: Grade


@dataclass(frozen=True, slots=True, kw_only=True)
class ItemScore:
    """One item of a run, joined to its answer key and its grades."""

    key: str
    findings: Findings
    defects: tuple[DefectScore, ...]
    """Empty when the outcome is not scored."""
    extras: tuple[Extra, ...]

    @property
    def scored(self) -> bool:
        return self.findings.outcome in SCORED_OUTCOMES

    def hits(self, buckets: tuple[Bucket, ...]) -> int:
        """The defects in `buckets` that the reply hit."""
        return sum(defect.grade == "hit" for defect in self.defects if defect.bucket in buckets)


@dataclass(frozen=True, slots=True, kw_only=True)
class Tally:
    """Labelled defects, and how many of them a reply hit or reached in part."""

    n: int
    hit: int
    partial: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Recall:
    """One mode's recall: the defects it counts, overall, by class and by severity, and the items with a hit."""

    total: Tally
    by_class: Mapping[DefectClass, Tally]
    """Only the classes of the defects the mode counts, in `DEFECT_CLASSES` order. `by_severity` likewise."""
    by_severity: Mapping[Severity, Tally]
    items_with_hit: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Cost:
    """What a run's items cost: as booked, and at list price where an item records one."""

    items: int
    booked_usd: float
    """An item that recorded no booked cost adds nothing."""
    list_usd: float
    list_items: int
    """The items that record a list cost, the only ones `list_usd` sums."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Score:
    """One run's score on one set, or on several pooled."""

    items: int
    outcomes: Mapping[Outcome, tuple[str, ...]]
    """The keys of the items that ended in each outcome, for each outcome some item ended in, in `OUTCOMES` order."""
    scored: int
    buckets: Mapping[Bucket, Tally]
    """Every bucket, in `BUCKETS` order."""
    strict: Recall
    lenient: Recall
    empty: tuple[str, ...]
    """The `ok` items whose reply listed no finding."""
    rulings: Mapping[Ruling, tuple[str, ...]]
    """The keys of the items given each ruling, every ruling in `RULINGS` order; empty where no item records one, as
    for a role that rules on nothing."""
    extras: Mapping[Assessment, int]
    """The extras by assessment, every assessment in `ASSESSMENTS` order."""
    cost: Cost
    steps: tuple[int, ...]
    """The steps of each item that recorded them, in ascending order."""
    step_bound: int | None
    """The run's step bound, when it records one."""

    @property
    def at_bound(self) -> int | None:
        """The items that took the run's step bound, and so were cut off; None when the run records no bound."""
        bound = self.step_bound
        return None if bound is None else sum(steps >= bound for steps in self.steps)


@dataclass(frozen=True, slots=True, kw_only=True)
class Paired:
    """One mode's comparison of sides A and B, over the items every run scored. A side's hits on an item are summed
    over its runs, and `defects` counts each defect once a run, so hits over defects is a side's recall averaged over
    its runs."""

    defects: int
    hits_a: int
    hits_b: int
    a_higher: int
    """The items on which A hit more of the mode's defects than B. `b_higher` and `equal` likewise."""
    b_higher: int
    equal: int
    sign_p: float
    """The exact two-sided sign test over the items whose hits differ."""
    interval: tuple[int, int]
    """The paired bootstrap's interval for A's hits less B's."""
    both: int
    """The defects both sides hit, each in any of its runs. `a_only` and `b_only` likewise."""
    a_only: int
    b_only: int
    run_hits_a: tuple[int, ...]
    """Each run of A's own hits, in the order A names them. `run_hits_b` likewise."""
    run_hits_b: tuple[int, ...]

    @property
    def run_defects(self) -> int:
        """The mode's defects as one run reads them."""
        return self.defects // len(self.run_hits_a)


@dataclass(frozen=True, slots=True, kw_only=True)
class Comparison:
    """Sides A and B, item by item. Each side's cost sums its runs' paired items only, so its cost per hit reads one
    set of items."""

    paired: tuple[str, ...]
    unpaired: tuple[tuple[str, tuple[Outcome, ...], tuple[Outcome, ...]], ...]
    """Each item that some run did not score: its key, then the outcome of each run of A and of B, in run order."""
    strict: Paired
    lenient: Paired
    cost_a: Cost
    cost_b: Cost
    seed: int
    resamples: int


def item_score(
    *,
    key: str,
    labels: LabelSet,
    calls: Calls,
    set_policy: Policy,
    findings: Findings,
    match: Match | None,
) -> ItemScore:
    """Item `key` of a run, joined to its answer key and its grades in one round. Raises ValueError for a scored
    item with no grades, which `checks.check_graded` reports."""
    if findings.outcome not in SCORED_OUTCOMES:
        return ItemScore(key=key, findings=findings, defects=(), extras=())
    if match is None:
        raise ValueError(f"{key}: a scored item has no grades, which checks.check_graded reports")
    grades = {grade.id: grade.verdict for grade in match.defects}
    defects = tuple(
        DefectScore(
            id=defect.id,
            class_=defect.class_,
            severity=defect.severity,
            bucket=bucket(labels, defect, calls, set_policy),
            grade=grades[defect.id],
        )
        for defect in labels.defects
    )
    return ItemScore(key=key, findings=findings, defects=defects, extras=match.extra)


def score(items: Sequence[ItemScore], step_bound: int | None) -> Score:
    """The score of `items`, a run's on one set or on several, under the run's `step_bound`."""
    scored = [item for item in items if item.scored]
    defects = [defect for item in scored for defect in item.defects]
    outcomes = {outcome: tuple(item.key for item in items if item.findings.outcome == outcome) for outcome in OUTCOMES}
    assessed = Counter(extra.assessment for item in scored for extra in item.extras)
    ruled = [item for item in items if item.findings.ruling is not None]
    rulings = {ruling: tuple(item.key for item in ruled if item.findings.ruling == ruling) for ruling in RULINGS}
    return Score(
        items=len(items),
        outcomes={outcome: keys for outcome, keys in outcomes.items() if keys},
        scored=len(scored),
        buckets={name: _tally(defect for defect in defects if defect.bucket == name) for name in BUCKETS},
        strict=_recall(scored, STRICT),
        lenient=_recall(scored, LENIENT),
        empty=tuple(item.key for item in scored if item.findings.findings == ()),
        rulings=rulings if ruled else {},
        extras={assessment: assessed[assessment] for assessment in ASSESSMENTS},
        cost=_cost(items),
        steps=tuple(sorted(item.findings.steps for item in items if item.findings.steps is not None)),
        step_bound=step_bound,
    )


def compare(
    a: Sequence[Sequence[ItemScore]], b: Sequence[Sequence[ItemScore]], seed: int, resamples: int = stats.RESAMPLES
) -> Comparison:
    """Side A's runs `a` and side B's `b`, each run's items, paired by key, with each mode's bootstrap drawn from
    `seed`. An item is paired only where every run scored it. Both sides hold as many runs, so each item's difference
    in summed hits stays a whole number.

    Raises:
        ValueError: the sides hold no runs or different numbers of them, or the runs hold different items: a
            comparison reads one selection for every run.
    """
    if not a or len(a) != len(b):
        raise ValueError(f"the sides hold {len(a)} and {len(b)} runs: each needs as many, one or more")
    side_a, side_b = ([{item.key: item for item in run} for run in side] for side in (a, b))
    keys = [item.key for item in a[0]]
    if any(sorted(run) != sorted(keys) for run in (*side_a, *side_b)):
        raise ValueError("the runs are scored on different items")
    paired = tuple(key for key in keys if all(run[key].scored for run in (*side_a, *side_b)))
    on_a, on_b = ([[run[key] for key in paired] for run in side] for side in (side_a, side_b))
    return Comparison(
        paired=paired,
        unpaired=tuple(
            (
                key,
                tuple(run[key].findings.outcome for run in side_a),
                tuple(run[key].findings.outcome for run in side_b),
            )
            for key in keys
            if key not in paired
        ),
        strict=_paired(on_a, on_b, STRICT, seed, resamples),
        lenient=_paired(on_a, on_b, LENIENT, seed, resamples),
        cost_a=_cost(item for run in on_a for item in run),
        cost_b=_cost(item for run in on_b for item in run),
        seed=seed,
        resamples=resamples,
    )


def _tally(defects: Iterable[DefectScore]) -> Tally:
    grades = Counter(defect.grade for defect in defects)
    return Tally(n=grades.total(), hit=grades["hit"], partial=grades["partial"])


def _recall(items: Sequence[ItemScore], buckets: tuple[Bucket, ...]) -> Recall:
    counted = [defect for item in items for defect in item.defects if defect.bucket in buckets]
    classes = {defect.class_ for defect in counted}
    severities = {defect.severity for defect in counted}
    return Recall(
        total=_tally(counted),
        by_class={name: _tally(d for d in counted if d.class_ == name) for name in DEFECT_CLASSES if name in classes},
        by_severity={
            name: _tally(d for d in counted if d.severity == name) for name in SEVERITIES if name in severities
        },
        items_with_hit=sum(item.hits(buckets) > 0 for item in items),
    )


def _cost(items: Iterable[ItemScore]) -> Cost:
    findings = [item.findings for item in items]
    listed = [found.list_cost_usd for found in findings if found.list_cost_usd is not None]
    return Cost(
        items=len(findings),
        booked_usd=sum(found.cost_usd or 0.0 for found in findings),
        list_usd=sum(listed),
        list_items=len(listed),
    )


def _paired(
    a: Sequence[Sequence[ItemScore]],
    b: Sequence[Sequence[ItemScore]],
    buckets: tuple[Bucket, ...],
    seed: int,
    resamples: int,
) -> Paired:
    """One mode over each run of A's paired items and each of B's, every run's in one order of items."""

    def hits(items: Iterable[ItemScore]) -> int:
        return sum(item.hits(buckets) for item in items)

    def hit(runs: Sequence[Sequence[ItemScore]]) -> set[tuple[str, str]]:
        return {
            (item.key, d.id)
            for run in runs
            for item in run
            for d in item.defects
            if d.bucket in buckets and d.grade == "hit"
        }

    differences = [hits(xs) - hits(ys) for xs, ys in zip(zip(*a, strict=True), zip(*b, strict=True), strict=True)]
    a_higher, b_higher = sum(diff > 0 for diff in differences), sum(diff < 0 for diff in differences)
    hit_a, hit_b = hit(a), hit(b)
    run_hits_a, run_hits_b = tuple(map(hits, a)), tuple(map(hits, b))
    return Paired(
        defects=len(a) * sum(defect.bucket in buckets for item in a[0] for defect in item.defects),
        hits_a=sum(run_hits_a),
        hits_b=sum(run_hits_b),
        a_higher=a_higher,
        b_higher=b_higher,
        equal=len(differences) - a_higher - b_higher,
        sign_p=stats.sign_test(a_higher, b_higher),
        interval=stats.paired_bootstrap(differences, seed, resamples),
        both=len(hit_a & hit_b),
        a_only=len(hit_a - hit_b),
        b_only=len(hit_b - hit_a),
        run_hits_a=run_hits_a,
        run_hits_b=run_hits_b,
    )
