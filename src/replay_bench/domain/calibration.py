"""A calibration: grades drawn from a round for a person to call blind, and their calls compared with each matcher
that graded them.

Two matchers that agree can share a bias, so their agreement cannot show it; a person's calls on the same grades can.
A person is asked for calls, not a verdict. A verdict grades every defect on every side of a bundle and accounts for
each finding, where a calibration asks only about the grades it drew. So a calibration holds those grades, the person
calls each one, and the comparison reads only them.

The grades are drawn one of two ways. `split` takes those a pair of matchers fall apart on, hit or not, to tell which
of the two is right there. `sample` takes, from the grades the round's pair read alike, as many both graded `hit` as
both graded less, so a bias the pair share shows whichever way it leans.

A matcher's grade on a drawn grade reaches a report only through `compare`, which refuses calls that
`checks.check_spot_calls` would not pass: until the person has called every drawn grade, no matcher's grade on one is
shown.
"""

import random
from collections.abc import Iterable, Mapping, Sequence

from replay_bench.domain.checks import check_spot_calls
from replay_bench.domain.matching import Agreement, Compared, agreement, grades_of
from replay_bench.domain.model import Bundle, Calibration, Grade, Spot, SpotCall, Verdict


def split(
    pair: tuple[str, str], bundles: Mapping[str, Bundle], first: Mapping[str, Verdict], second: Mapping[str, Verdict]
) -> tuple[Spot, ...]:
    """Every grade on which `pair`'s two matchers, through their verdicts `first` and `second`, fall apart on hit or
    not, in the round's order."""
    return tuple(entry.spot for entry in agreement(pair, bundles, first, second).hit_disputes)


def agreed(
    pair: tuple[str, str], bundles: Mapping[str, Bundle], first: Mapping[str, Verdict], second: Mapping[str, Verdict]
) -> tuple[tuple[Spot, ...], tuple[Spot, ...]]:
    """The grades `pair`'s two matchers, through their verdicts `first` and `second`, read alike on hit or not, in the
    round's order: those both graded `hit`, and those both graded less."""
    alike = [entry for entry in agreement(pair, bundles, first, second).compared if entry.hit_agreed]
    return (
        tuple(entry.spot for entry in alike if entry.grades[0] == "hit"),
        tuple(entry.spot for entry in alike if entry.grades[0] != "hit"),
    )


def sample(halves: Sequence[Sequence[Spot]], each: int, seed: int) -> tuple[tuple[Spot, ...], ...]:
    """`each` grades of every one of `halves`, in turn, drawn from `seed`: all of a half that holds fewer, and none of
    another half in their place. The same halves, `each` and `seed` draw the same grades."""
    rng = random.Random(seed)
    return tuple(tuple(rng.sample(half, min(each, len(half)))) for half in halves)


def drawn(bundles: Mapping[str, Bundle], groups: Iterable[Sequence[Spot]]) -> tuple[Spot, ...]:
    """The grades of every one of `groups`, each once, in the round's order of bundles, sides and defects."""
    held = {spot for spots in groups for spot in spots}
    order = [
        (key, side.side, defect.id)
        for key, bundle in bundles.items()
        for side in bundle.sides
        for defect in bundle.defects
    ]
    return tuple(spot for spot in order if spot in held)


def compare(
    calibration: Calibration,
    calls: Mapping[Spot, SpotCall],
    bundles: Mapping[str, Bundle],
    verdicts: Mapping[str, Mapping[str, Verdict]],
) -> tuple[Agreement, ...]:
    """The person's `calls` against each matcher in `verdicts`, by matcher id in its order, on every drawn grade whose
    bundle that matcher holds a verdict on: one agreement each, the person first. `verdicts` holds only verdicts that
    pass `checks.check_verdict`.

    Raises:
        ValueError: `calls` has a problem `checks.check_spot_calls` names. A matcher's grade is not read until the
            person has called every drawn grade.
    """
    if problems := check_spot_calls(calibration, calls, bundles):
        raise ValueError(f"the calls have problems, the first {problems[0]}: no matcher's grade is read before")
    called = {spot: _grade(calls[spot]) for spot in calibration.spots}
    return tuple(_against(calibration.by, name, called, held) for name, held in verdicts.items())


def _against(by: str, name: str, called: Mapping[Spot, Grade], verdicts: Mapping[str, Verdict]) -> Agreement:
    graded = {key: grades_of(verdict) for key, verdict in verdicts.items()}
    compared = tuple(
        Compared(key=key, side=side, defect=defect, grades=(grade, graded[key][side, defect]))
        for (key, side, defect), grade in called.items()
        if key in graded
    )
    return Agreement(matchers=(by, name), bundles=len({entry.key for entry in compared}), compared=compared)


def _grade(call: SpotCall) -> Grade:
    if call.grade is None:
        raise ValueError("an uncalled grade passed the checks")
    return call.grade
