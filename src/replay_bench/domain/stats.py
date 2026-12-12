"""The statistics a score and a comparison report: an exact sign test, a seeded paired bootstrap, and a Wilson
interval for a recall. The bootstrap takes its seed, so one seed always gives one interval."""

import math
import random
from collections.abc import Sequence
from statistics import NormalDist

CONFIDENCE = 0.95
RESAMPLES = 10_000
_Z = NormalDist().inv_cdf(1 - (1 - CONFIDENCE) / 2)


def sign_test(up: int, down: int) -> float:
    """The exact two-sided sign test's p-value for `up` pairs that differ one way and `down` the other. The caller
    leaves out the tied pairs. 1 when no pair differs."""
    differ = up + down
    tail = sum(math.comb(differ, k) for k in range(min(up, down) + 1)) / 2**differ
    return min(1.0, 2 * tail)


def paired_bootstrap(differences: Sequence[int], seed: int, resamples: int = RESAMPLES) -> tuple[int, int]:
    """The percentile interval, at `CONFIDENCE`, of the sum of the per-item `differences`. The items are resampled
    with replacement `resamples` times, drawing from `random.Random(seed)`. With no items the interval is (0, 0)."""
    if not differences:
        return 0, 0
    draw = random.Random(seed)
    sums = sorted(sum(draw.choices(differences, k=len(differences))) for _ in range(resamples))
    tail = (1 - CONFIDENCE) / 2
    return sums[round(tail * (resamples - 1))], sums[round((1 - tail) * (resamples - 1))]


def wilson(successes: int, trials: int) -> tuple[float, float]:
    """The Wilson score interval, at `CONFIDENCE`, of `successes` in `trials`. With no trials it is (0, 1)."""
    if not trials:
        return 0.0, 1.0
    share = successes / trials
    z2 = _Z * _Z
    centre = (share + z2 / (2 * trials)) / (1 + z2 / trials)
    half = _Z * math.sqrt(share * (1 - share) / trials + z2 / (4 * trials * trials)) / (1 + z2 / trials)
    return max(0.0, centre - half), min(1.0, centre + half)
