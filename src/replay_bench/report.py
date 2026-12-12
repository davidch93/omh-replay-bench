"""What `bench score`, `bench compare`, `bench match check` and `bench match agree` print, as text lines and as JSON,
from the domain's scores and a round's agreement; and the sheet `bench match draw` writes for a person to call a
calibration's grades from.

Pure: the command gathers the values, and prints or writes what these return. The JSON carries `schema_version` and
holds every figure the text prints, every item key it lists, and each recall's Wilson interval.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from statistics import median

from replay_bench.domain import stats
from replay_bench.domain.checks import Problem
from replay_bench.domain.matching import Agreement, Compared
from replay_bench.domain.model import (
    GRADES,
    Applied,
    Attempt,
    Bundle,
    BundleSide,
    Calibration,
    Finding,
    Grade,
    KitImport,
    MatcherRecord,
    RunFacts,
    Sample,
    Settlement,
    Spot,
    SpotCall,
)
from replay_bench.domain.parse import SCHEMA_VERSION
from replay_bench.domain.policy import Bucket
from replay_bench.domain.scoring import Comparison, Cost, Paired, Recall, Score, Tally

APART: tuple[Bucket, ...] = ("pre-existing", "excluded-fixer", "called-off")
"""The buckets no score counts, each reported apart."""

type Json = dict[str, object]

PROVISIONAL = (
    "  PROVISIONAL: the round's matchers disagree on grades no settlement has decided, and each was applied with the "
    "first matcher's grade (bench match check names them)"
)


@dataclass(frozen=True, slots=True, kw_only=True)
class ReadSet:
    """A set a report read: its content hash now, and the one the run recorded where that differs."""

    id: str
    content_hash: str
    recorded_hash: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RunScore:
    """One run's score in one round: on each set, and pooled when it covers several."""

    run: str
    round: str
    graded: KitImport | Applied
    sets: tuple[tuple[ReadSet, Score], ...]
    pooled: Score | None


@dataclass(frozen=True, slots=True, kw_only=True)
class SideRun:
    """A run on one side of a comparison, and the facts it ran on: None for a run imported from a kit."""

    id: str
    facts: RunFacts | None


@dataclass(frozen=True, slots=True, kw_only=True)
class RunComparison:
    """Side `a`'s runs against side `b`'s, all graded in `round`, on `sets` pooled."""

    a: tuple[SideRun, ...]
    """In the order the side names them. `b` likewise."""
    b: tuple[SideRun, ...]
    round: str
    sets: tuple[ReadSet, ...]
    """Each set as every run is scored on it now. No run's recorded hash is reported: the pairing reads one key."""
    comparison: Comparison
    provisional: bool = False
    """Whether any run's grades in the round are provisional."""


def score_lines(report: RunScore) -> list[str]:
    lines = [f"run {report.run}, round {report.round}: {_graded(report.graded)}"]
    if isinstance(report.graded, Applied) and report.graded.provisional:
        lines.append(PROVISIONAL)
    for read, score in report.sets:
        lines += _score_lines(f"set {read.id}", score, _content(read))
    if report.pooled is not None:
        lines += _score_lines("pooled", report.pooled, f"sets {', '.join(read.id for read, _ in report.sets)}")
    return lines


def score_json(report: RunScore) -> Json:
    return {
        "schema_version": SCHEMA_VERSION,
        "run": report.run,
        "round": report.round,
        "graded": _graded_json(report.graded),
        "provisional": isinstance(report.graded, Applied) and report.graded.provisional,
        "sets": [_read_json(read) | {"score": _score_json(score)} for read, score in report.sets],
        "pooled": None if report.pooled is None else _score_json(report.pooled),
    }


def compare_lines(report: RunComparison) -> list[str]:
    found, runs = report.comparison, len(report.a)
    sets = "; ".join(f"set {read.id}, {_content(read)}" for read in report.sets)
    unpaired = ", ".join(f"{key} (A {','.join(a)}, B {','.join(b)})" for key, a, b in found.unpaired) or "none"
    lines = [
        f"compare {_named(report.a)} (A) with {_named(report.b)} (B), round {report.round}; {sets}",
        *([PROVISIONAL] if report.provisional else []),
        f"  paired: {len(found.paired)} items; not paired: {unpaired}",
    ]
    if runs > 1:
        strict = found.strict
        for side, named, hits in (("A", report.a, strict.run_hits_a), ("B", report.b, strict.run_hits_b)):
            lines += [
                f"  run {run.id} ({side}), {_made(run.facts)}: strict hits {hit} of {strict.run_defects}"
                for run, hit in zip(named, hits, strict=True)
            ]
    differ = found.lenient.defects != found.strict.defects
    modes = [("strict", found.strict), ("lenient", found.lenient)] if differ else [("strict = lenient", found.strict)]
    for name, paired in modes:
        lines += _paired_lines(name, paired, found)
    summed = f", summed over {runs} runs" if runs > 1 else ""
    lines.append(f"  cost of the paired items{summed}, A: {_cost(found.cost_a, found.strict.hits_a)}")
    lines.append(f"  cost of the paired items{summed}, B: {_cost(found.cost_b, found.strict.hits_b)}")
    return lines


def compare_json(report: RunComparison) -> Json:
    """`runs`, each run's facts and own strict hits, is there only when a side pools runs, as the text's run lines
    are."""
    found = report.comparison
    return {
        "schema_version": SCHEMA_VERSION,
        "a": _named(report.a),
        "b": _named(report.b),
        "round": report.round,
        "provisional": report.provisional,
        "sets": [{"id": read.id, "content_hash": read.content_hash} for read in report.sets],
        "paired": list(found.paired),
        "unpaired": [{"key": key, "a": ",".join(a), "b": ",".join(b)} for key, a, b in found.unpaired],
        **({"runs": _side_runs_json(report)} if len(report.a) > 1 else {}),
        "strict": _paired_json(found.strict),
        "lenient": _paired_json(found.lenient),
        "cost": {"a": _cost_json(found.cost_a), "b": _cost_json(found.cost_b)},
        "seed": found.seed,
        "resamples": found.resamples,
    }


@dataclass(frozen=True, slots=True, kw_only=True)
class MatcherSummary:
    """One matcher of a round: what runs it, how many bundles it graded, and every session it ran."""

    id: str
    record: MatcherRecord | None
    """None for a matcher whose verdicts were written by hand."""
    paired: bool
    """Whether it is one of the pair whose agreement makes a grade final, or only settles their disputes."""
    verdicts: int
    attempts: tuple[Attempt, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class RoundCheck:
    """A round as `bench match check` reads it: its matchers, the pair's agreement, the disputes still open and the
    settlements that decide the rest, and every problem."""

    round: str
    pair: tuple[str, str]
    """The round's own pair, whose agreement makes a grade final."""
    runs: tuple[str, ...]
    sets: tuple[str, ...]
    bundles: int
    matchers: tuple[MatcherSummary, ...]
    agreement: Agreement
    """Of the round's pair, or of the two matchers `--pair` named."""
    settlements: tuple[Settlement, ...]
    """The settlements that decide a dispute as it stands."""
    unsettled: tuple[Compared, ...]
    problems: tuple[tuple[str, Problem], ...]


def check_lines(report: RoundCheck) -> list[str]:
    found = report.agreement
    first, second = found.matchers
    lines = [
        f"round {report.round}: runs {', '.join(report.runs)} on sets {', '.join(report.sets)}; {report.bundles} "
        f"bundles; matchers {', '.join(report.pair)}",
        *(f"  {_matcher(summary, report.bundles)}" for summary in report.matchers),
        f"  agreement of {first} and {second} over {found.bundles} bundles: {found.agreed} of {len(found.compared)} "
        f"grades ({_rate(found.agreed, len(found.compared))}); hit or not {found.hit_agreed} of "
        f"{len(found.compared)} ({_rate(found.hit_agreed, len(found.compared))})",
        f"    {first} by {second}: " + "; ".join(_row(found, grade) for grade in GRADES),
    ]
    disputes = found.disputes
    if disputes:
        lines.append(f"  disputes: {len(disputes)}, {len(disputes) - len(report.unsettled)} settled")
    settled = {(entry.key, entry.side, entry.defect): entry for entry in report.settlements}
    for dispute in disputes:
        graded = (
            f"{dispute.key} {dispute.side} {dispute.defect}: {first} {dispute.grades[0]}, {second} {dispute.grades[1]}"
        )
        entry = settled.get(dispute.spot)
        lines.append(
            f"    {graded}; " + (f"settled {entry.final} by {entry.by} ({entry.settled_by})" if entry else "open")
        )
    if report.problems:
        lines += ["problems:", *(f"  {at}: {problem}" for at, problem in report.problems)]
    return lines


def check_json(report: RoundCheck) -> Json:
    found = report.agreement
    settled = {(entry.key, entry.side, entry.defect): entry for entry in report.settlements}
    return {
        "schema_version": SCHEMA_VERSION,
        "round": report.round,
        "pair": list(report.pair),
        "runs": list(report.runs),
        "sets": list(report.sets),
        "bundles": report.bundles,
        "matchers": [_matcher_json(summary) for summary in report.matchers],
        "agreement": {
            "matchers": list(found.matchers),
            "bundles": found.bundles,
            "compared": len(found.compared),
            "agreed": found.agreed,
            "hit_agreed": found.hit_agreed,
            "confusion": [{"grades": [first, second], "n": n} for (first, second), n in found.confusion.items()],
        },
        "disputes": [
            {"key": dispute.key, "side": dispute.side, "defect": dispute.defect, "grades": list(dispute.grades)}
            | (
                {"settled": {"final": entry.final, "by": entry.by, "settled_by": entry.settled_by, "why": entry.why}}
                if (entry := settled.get(dispute.spot))
                else {"settled": None}
            )
            for dispute in found.disputes
        ],
        "problems": [
            {"at": at, "rule": problem.rule, "where": problem.where, "detail": problem.detail}
            for at, problem in report.problems
        ],
    }


@dataclass(frozen=True, slots=True, kw_only=True)
class CalibrationReport:
    """A person's calls on a calibration's grades, against each matcher of its round."""

    round: str
    id: str
    calibration: Calibration
    calls: Mapping[Spot, SpotCall]
    buckets: Mapping[Spot, Bucket]
    """The bucket of each drawn grade's defect, under its set's policy and the maintainer's calls."""
    agreements: tuple[Agreement, ...]
    """The person first in each."""


def calibration_lines(report: CalibrationReport) -> list[str]:
    drawn, by = report.calibration.spots, report.calibration.by
    called = Counter(report.calls[spot].grade for spot in drawn)
    lines = [
        f"calibration {report.id} of round {report.round}: {len(drawn)} grades called by {by}, "
        f"{_how(report.calibration)}",
        f"  {by}'s calls: " + ", ".join(f"{grade} {called[grade]}" for grade in GRADES),
    ]
    for found in report.agreements:
        strict = _strict(found, report.buckets)
        lines += [
            f"  {by} and {found.matchers[1]} over {found.bundles} bundles: {found.agreed} of {len(found.compared)} "
            f"grades agree ({_rate(found.agreed, len(found.compared))}); hit or not {found.hit_agreed} of "
            f"{len(found.compared)} ({_rate(found.hit_agreed, len(found.compared))}); strict, hit or not "
            f"{strict.hit_agreed} of {len(strict.compared)}",
            f"    {by} by {found.matchers[1]}: " + "; ".join(_row(found, grade) for grade in GRADES),
        ]
    lines.append("  grades:")
    for spot in drawn:
        theirs = ", ".join(f"{name} {grade or 'not graded'}" for name, grade in _graded_by(report, spot))
        lines.append(f"    {' '.join(spot)} ({report.buckets[spot]}): {by} {report.calls[spot].grade}; {theirs}")
    return lines


def calibration_json(report: CalibrationReport) -> Json:
    called = Counter(report.calls[spot].grade for spot in report.calibration.spots)
    return {
        "schema_version": SCHEMA_VERSION,
        "round": report.round,
        "calibration": report.id,
        "by": report.calibration.by,
        "splits": [list(pair) for pair in report.calibration.splits],
        "sample": _sample_json(report.calibration.sample),
        "calls": {grade: called[grade] for grade in GRADES},
        "agreements": [_agreement_json(found, report.buckets) for found in report.agreements],
        "grades": [
            {
                "key": key,
                "side": side,
                "defect": defect,
                "bucket": report.buckets[key, side, defect],
                "call": {"grade": report.calls[key, side, defect].grade, "why": report.calls[key, side, defect].why},
                "matchers": {name: grade for name, grade in _graded_by(report, (key, side, defect))},
            }
            for key, side, defect in report.calibration.spots
        ],
    }


def sheet_text(
    round_id: str,
    calibration_id: str,
    calibration: Calibration,
    bundles: Mapping[str, Bundle],
    trees: Mapping[str, Path],
) -> str:
    """The sheet a person calls `calibration`'s grades from: each drawn grade's defect, and the findings of the side it
    sits on, from the round's `bundles`, with the item's tree. It shows no grade any matcher gave, and tells the
    person that nothing else the round holds or prints is blind.

    Of a sample it says only that: not that the pair agreed on each grade, nor that half are hits, since a person who
    knows the rate leans toward it."""
    by_side: dict[tuple[str, str], list[str]] = {}
    for key, side, defect in calibration.spots:
        by_side.setdefault((key, side), []).append(defect)
    how = _how(calibration) if calibration.sample is None else f"a seeded sample of round {round_id}'s grades"
    lines = [
        f"# Calibration {calibration_id} of round {round_id}",
        "",
        f"{len(calibration.spots)} grades for {calibration.by} to call, {how}. Call each in `calls.toml`, beside this "
        "file, under its item key, side and defect id as the headings below give them: `hit`, `partial` or `miss` as "
        "you judge it, with the reason that decided it. Only `hit` counts toward a recall. Each item's tree is its "
        "checkout at `pre_review_head`, as a matcher reads it.",
        "",
        "Nothing here shows a grade any matcher gave, and `bench match agree` shows none until every grade is "
        f"called. Nothing else is blind: until you have called every grade, run no command on round {round_id} but "
        "`bench match agree`, read none of its files but this one and `calls.toml`, and leave the matcher prompt's "
        "rules unread. Your calls are what those rules are measured against.",
    ]
    for (key, side), defects in by_side.items():
        bundle = bundles[key]
        held = next(entry for entry in bundle.sides if entry.side == side)
        lines += ["", f"## {key}, side {side}", "", f"Tree: `{trees[key]}`", "", "### To call", ""]
        for defect in (entry for entry in bundle.defects if entry.id in defects):
            lines += [
                f"- **{defect.id}**: {defect.statement}",
                f"  - {defect.class_}, {defect.severity}; where: {_places(defect.where)}",
                f"  - evidence: {defect.evidence}",
            ]
        lines += ["", f"### Side {side}'s findings", "", *_side_lines(held)]
    return "\n".join(lines) + "\n"


def _agreement_json(found: Agreement, buckets: Mapping[Spot, Bucket]) -> Json:
    strict = _strict(found, buckets)
    return {
        "matchers": list(found.matchers),
        "bundles": found.bundles,
        "compared": len(found.compared),
        "agreed": found.agreed,
        "hit_agreed": found.hit_agreed,
        "strict": {"compared": len(strict.compared), "hit_agreed": strict.hit_agreed},
        "confusion": [{"grades": [first, second], "n": n} for (first, second), n in found.confusion.items()],
    }


def _side_lines(side: BundleSide) -> list[str]:
    if side.findings is None:
        return [side.note, "", "```text", side.raw, "```"]
    if not side.findings:
        return ["No findings."]
    return [line for finding in side.findings for line in _finding_lines(finding)]


def _finding_lines(finding: Finding) -> list[str]:
    return [f"- **{finding.id}** ({finding.severity}): {finding.statement}", f"  - where: {_places(finding.where)}"]


def _places(where: Sequence[str]) -> str:
    return ", ".join(f"`{place}`" for place in where) if where else "not given"


def _how(calibration: Calibration) -> str:
    """How a calibration was drawn, as a clause. A sample's names its pair and its halves, which only a report read
    once every grade is called may give."""
    if (sample := calibration.sample) is None:
        return f"drawn where {_splits(calibration)} fall apart on hit or not"
    first, second = sample.matchers
    return (
        f"sampled with seed {sample.seed} from the grades {first} and {second} agree on, hit or not: {sample.size} "
        "asked, half both graded hit and half both graded less"
    )


def _sample_json(sample: Sample | None) -> Json | None:
    return None if sample is None else {"matchers": list(sample.matchers), "size": sample.size, "seed": sample.seed}


def _splits(calibration: Calibration) -> str:
    """The pairs a calibration drew from, as the subject of a clause: `m1 and r7`, or `m1 and r7, or m2 and r7,`."""
    pairs = [" and ".join(pair) for pair in calibration.splits]
    return pairs[0] if len(pairs) == 1 else ", or ".join(pairs) + ","


def _strict(found: Agreement, buckets: Mapping[Spot, Bucket]) -> Agreement:
    """`found` on only the grades whose defect a strict score counts."""
    kept = tuple(entry for entry in found.compared if buckets[entry.spot] == "strict")
    return Agreement(matchers=found.matchers, bundles=len({entry.key for entry in kept}), compared=kept)


def _graded_by(report: CalibrationReport, spot: Spot) -> list[tuple[str, Grade | None]]:
    """Each matcher's grade on `spot`, in the report's order: None where it holds no verdict on the bundle."""
    return [
        (found.matchers[1], next((entry.grades[1] for entry in found.compared if entry.spot == spot), None))
        for found in report.agreements
    ]


def _matcher(summary: MatcherSummary, bundles: int) -> str:
    record = summary.record
    runs = (
        f"claude {record.model} (Claude Code {record.claude}, prompt {record.prompt_sha256[:12]})"
        if record
        else "by hand"
    )
    graded = f"{summary.verdicts} of {bundles} bundles graded" if summary.paired else f"{summary.verdicts} verdicts"
    role = "" if summary.paired else ", settles the pair's disputes"
    line = f"{summary.id}: {runs}{role}: {graded}"
    if attempts := summary.attempts:
        outcomes = Counter(attempt.outcome for attempt in attempts)
        cost = sum(attempt.cost_usd or 0.0 for attempt in attempts)
        served = sorted({model for attempt in attempts for model in attempt.models})
        line += (
            f"; {len(attempts)} sessions, {outcomes['rejected']} rejected, {outcomes['failed']} failed, ${cost:.2f}"
            + (f"; served {', '.join(served)}" if served else "")
        )
    return line


def _matcher_json(summary: MatcherSummary) -> Json:
    record = summary.record
    return {
        "id": summary.id,
        "paired": summary.paired,
        "record": None
        if record is None
        else {
            "model": record.model,
            "claude": record.claude,
            "prompt_sha256": record.prompt_sha256,
            "schema_sha256": record.schema_sha256,
        },
        "verdicts": summary.verdicts,
        "sessions": len(summary.attempts),
        "outcomes": dict(Counter(attempt.outcome for attempt in summary.attempts)),
        "cost_usd": sum(attempt.cost_usd or 0.0 for attempt in summary.attempts),
    }


def _row(found: Agreement, first: Grade) -> str:
    counts = ", ".join(f"{second} {found.confusion[first, second]}" for second in GRADES)
    return f"{first}: {counts}"


def _rate(part: int, whole: int) -> str:
    """A share to one decimal place: an agreement bar sits near 100%, where a whole percent hides what decides."""
    return f"{part / whole:.1%}" if whole else "n/a"


def _graded(graded: KitImport | Applied) -> str:
    if isinstance(graded, KitImport):
        return f"grades imported from {graded.source} on {graded.imported}"
    applied = f"grades applied on {graded.applied} from matchers {', '.join(graded.matchers)}"
    return f"{applied}, {graded.settled} of their disputes settled" if graded.settled else applied


def _graded_json(graded: KitImport | Applied) -> Json:
    if isinstance(graded, KitImport):
        return {"source": graded.source, "imported": graded.imported.isoformat()}
    return {
        "matchers": list(graded.matchers),
        "applied": graded.applied.isoformat(),
        "settled": graded.settled,
        "unsettled": graded.unsettled,
    }


def _score_lines(title: str, score: Score, read: str) -> list[str]:
    lines = [f"{title}: {score.items} items, {score.scored} scored; {read}"]
    differ = score.buckets["lenient-only"].n > 0
    modes = [("strict", score.strict), ("lenient", score.lenient)] if differ else [("strict = lenient", score.strict)]
    for name, recall in modes:
        lines.append(f"  {name}: {_recall(recall.total)}; items with a hit {recall.items_with_hit}/{score.scored}")
    lines.append("  apart: " + "; ".join(f"{name} {_apart(score.buckets[name])}" for name in APART))
    for name, recall in modes:
        lines.append(f"  {name} by class, hit/n (hit or partial): {_by(recall.by_class)}")
        lines.append(f"  {name} by severity: {_by(recall.by_severity)}")
    unparsed = score.outcomes.get("unparsed", ())
    lines.append(f"  replies: empty {_keys(score.empty)}; unparsed {_keys(unparsed)}")
    if score.rulings:
        lines.append("  rulings: " + "; ".join(f"{name} {_keys(keys)}" for name, keys in score.rulings.items()))
    extras = sum(score.extras.values())
    per_item = f", {extras / score.scored:.1f} per scored item" if score.scored else ""
    assessed = ", ".join(f"{name} {count}" for name, count in score.extras.items())
    lines.append(f"  extras: {extras}{per_item}; {assessed}")
    lines.append(f"  cost: {_cost(score.cost, score.strict.total.hit)}")
    lines.append(f"  steps: {_steps(score)}")
    lines.append("  outcomes: " + "; ".join(_outcome(name, keys) for name, keys in score.outcomes.items()))
    return lines


def _paired_lines(name: str, paired: Paired, found: Comparison) -> list[str]:
    low, high = paired.interval
    runs = len(paired.run_hits_a)
    over, summed, any_run = (
        (f" over {runs} runs a side", ", summed over the runs", " in any run") if runs > 1 else ("",) * 3
    )
    return [
        f"  {name}, {paired.defects} defects{over}: hits A {paired.hits_a}, B {paired.hits_b}{summed}; A less B "
        f"{paired.hits_a - paired.hits_b:+d}, {stats.CONFIDENCE:.0%} interval {low:+d} to {high:+d} "
        f"({found.resamples:,} paired bootstrap resamples, seed {found.seed})",
        f"    items: A higher {paired.a_higher}, B higher {paired.b_higher}, equal {paired.equal}; "
        f"sign test p = {paired.sign_p:.2g} (exact, two-sided)",
        f"    defects hit{any_run}: by both {paired.both}, A only {paired.a_only}, B only {paired.b_only}",
    ]


def _named(side: Sequence[SideRun]) -> str:
    """A side as the command named it: its runs as a comma list."""
    return ",".join(run.id for run in side)


def _made(facts: RunFacts | None) -> str:
    if facts is None:
        return "imported"
    system = facts.system_sha256[:12] if facts.system_sha256 else "none"
    return f"model {facts.model or 'none'}, system {system}"


def _content(read: ReadSet) -> str:
    moved = f" (the run recorded {read.recorded_hash})" if read.recorded_hash else ""
    return f"content {read.content_hash}{moved}"


def _recall(tally: Tally) -> str:
    low, high = stats.wilson(tally.hit, tally.n)
    either = tally.hit + tally.partial
    return (
        f"hit {tally.hit}/{tally.n} = {_share(tally.hit, tally.n)} ({stats.CONFIDENCE:.0%} CI {low:.0%} to "
        f"{high:.0%}); hit or partial {either}/{tally.n} = {_share(either, tally.n)}"
    )


def _share(part: int, whole: int) -> str:
    return f"{part / whole:.0%}" if whole else "n/a"


def _apart(tally: Tally) -> str:
    return f"hit {tally.hit}, partial {tally.partial} of {tally.n}" if tally.n else "none"


def _by[K: str](tallies: Mapping[K, Tally]) -> str:
    return "; ".join(f"{name} {t.hit}/{t.n} ({t.hit + t.partial})" for name, t in tallies.items()) or "none"


def _keys(keys: Sequence[str]) -> str:
    return f"{len(keys)} ({', '.join(keys)})" if keys else "0"


def _outcome(name: str, keys: Sequence[str]) -> str:
    return f"{name} {len(keys)}" if name == "ok" else f"{name} {_keys(keys)}"


def _cost(cost: Cost, strict_hits: int) -> str:
    def priced(usd: float) -> str:
        per_item = f", ${usd / cost.items:.2f} per item" if cost.items else ""
        per_hit = f", ${usd / strict_hits:.2f} per strict hit" if strict_hits else ""
        return f"${usd:.2f}{per_item}{per_hit}"

    if not cost.list_items:
        listed = "list price not recorded"
    elif cost.list_items < cost.items:
        listed = f"list ${cost.list_usd:.2f} on the {cost.list_items} of {cost.items} items that record it"
    else:
        listed = f"list {priced(cost.list_usd)}"
    return f"booked {priced(cost.booked_usd)}; {listed}"


def _steps(score: Score) -> str:
    if not score.steps:
        return "not recorded"
    taken = f"median {median(score.steps):g}, max {score.steps[-1]}"
    if score.step_bound is None:
        return f"{taken}; step bound not recorded"
    return f"{taken}; at the {score.step_bound}-step bound {score.at_bound}/{len(score.steps)}"


def _read_json(read: ReadSet) -> Json:
    return {"id": read.id, "content_hash": read.content_hash, "recorded_hash": read.recorded_hash}


def _tally_json(tally: Tally) -> Json:
    return {"n": tally.n, "hit": tally.hit, "partial": tally.partial}


def _recall_json(recall: Recall) -> Json:
    total = recall.total
    return {
        "total": _tally_json(total) | {"hit_interval": list(stats.wilson(total.hit, total.n))},
        "by_class": {name: _tally_json(tally) for name, tally in recall.by_class.items()},
        "by_severity": {name: _tally_json(tally) for name, tally in recall.by_severity.items()},
        "items_with_hit": recall.items_with_hit,
    }


def _cost_json(cost: Cost) -> Json:
    return {
        "items": cost.items,
        "booked_usd": cost.booked_usd,
        "list_usd": cost.list_usd,
        "list_items": cost.list_items,
    }


def _score_json(score: Score) -> Json:
    return {
        "items": score.items,
        "scored": score.scored,
        "outcomes": {name: list(keys) for name, keys in score.outcomes.items()},
        "buckets": {name: _tally_json(tally) for name, tally in score.buckets.items()},
        "strict": _recall_json(score.strict),
        "lenient": _recall_json(score.lenient),
        "empty": list(score.empty),
        **({"rulings": {name: list(keys) for name, keys in score.rulings.items()}} if score.rulings else {}),
        "extras": dict(score.extras),
        "cost": _cost_json(score.cost),
        "steps": list(score.steps),
        "step_bound": score.step_bound,
        "at_bound": score.at_bound,
    }


def _side_runs_json(report: RunComparison) -> Json:
    strict = report.comparison.strict
    return {
        side: [
            {
                "id": run.id,
                "made": "imported" if run.facts is None else "ran",
                "model": None if run.facts is None else run.facts.model,
                "system_sha256": None if run.facts is None else run.facts.system_sha256,
                "strict": {"defects": strict.run_defects, "hits": hit},
            }
            for run, hit in zip(named, hits, strict=True)
        ]
        for side, named, hits in (("a", report.a, strict.run_hits_a), ("b", report.b, strict.run_hits_b))
    }


def _paired_json(paired: Paired) -> Json:
    return {
        "defects": paired.defects,
        "hits_a": paired.hits_a,
        "hits_b": paired.hits_b,
        "a_higher": paired.a_higher,
        "b_higher": paired.b_higher,
        "equal": paired.equal,
        "sign_p": paired.sign_p,
        "interval": list(paired.interval),
        "both": paired.both,
        "a_only": paired.a_only,
        "b_only": paired.b_only,
    }
