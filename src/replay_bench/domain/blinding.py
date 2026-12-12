"""What a matcher sees of a round's runs: each item's answer key and the runs' findings on sides assigned at random,
with the text that would name a run scrubbed out.

A matcher grading a side it can name could favour the arm it expects, so a bundle carries no run's name, its host's or
arm's, the model that served it, or the path of the checkout it ran in, which holds the run's name. The scrub replaces
each with the same mark on every side, so it tells no side from another.
"""

import random
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from replay_bench.domain.model import (
    Assignment,
    Bundle,
    BundleDefect,
    BundleSide,
    Finding,
    Findings,
    LabelSet,
)

SIDES = "XYZABCDEFGHIJKLMNOPQRSTUVW"
"""The side names in the order they are dealt: X and Y first, as the old kits named a pair."""
REDACTED = "<redacted>"
"""What a name that would tell a run apart reads as."""
REPO = "<repo>"
"""What the path of a run's checkout reads as: the path inside it is kept."""
RAW_NOTE = "This reply holds no list of findings: grade it against its prose, citing no finding and listing no extra."

_WORD = r"[\w-]"
"""What a name continues with: a scrub replaces a name only where it stands whole, so `gpt-1` leaves `gpt-10` alone."""
_SEGMENT = r"[^/\s\"'`<>]+"


def assign(runs_by_key: Mapping[str, Sequence[str]], seed: int) -> Assignment:
    """Deal each item's runs onto sides, in a random order drawn per item from `seed`: the same seed and the same
    runs, in the same order, deal the same sides. An item with no runs gets no sides."""
    rng = random.Random(seed)
    sides: dict[str, Mapping[str, str]] = {}
    for key, runs in runs_by_key.items():
        if len(runs) > len(SIDES):
            raise ValueError(f"{key}: {len(runs)} runs, and a bundle has at most {len(SIDES)} sides")
        order = list(runs)
        rng.shuffle(order)
        if order:
            sides[key] = dict(zip(SIDES, order, strict=False))
    return Assignment(seed=seed, sides=sides)


@dataclass(frozen=True, slots=True)
class Scrub:
    """Replaces each of `names` where it stands whole, ignoring case, and the root of any checkout of an item, a path
    ending `work/<run>/<key>` as every runner has laid one out, keeping what follows it."""

    names: tuple[str, ...]

    def __call__(self, text: str, key: str) -> str:
        checkout = re.compile(rf"(?:/{_SEGMENT})*/work/{_SEGMENT}/{re.escape(key)}(?!{_WORD})")
        text = checkout.sub(REPO, text)
        if not self.names:
            return text
        longest_first = sorted(self.names, key=len, reverse=True)
        named = re.compile(
            rf"(?<!{_WORD})(?:{'|'.join(map(re.escape, longest_first))})(?!{_WORD})", flags=re.IGNORECASE
        )
        return named.sub(REDACTED, text)


def scrub_for(names: Iterable[str]) -> Scrub:
    """The scrub for a round's runs: every name that could tell one of them apart, empty ones dropped."""
    return Scrub(names=tuple(sorted({name for name in names if name})))


def bundle(key: str, labels: LabelSet, sides: Mapping[str, Findings], scrub: Scrub) -> Bundle:
    """Item `key`'s bundle: every labelled defect, whoever fixed it, since a score filters by policy and a bundle must
    not show the matcher which defects count; and each side's scored reply, scrubbed. An `unparsed` reply goes in as
    its raw text."""
    return Bundle(
        key=key,
        defects=tuple(
            BundleDefect(
                id=defect.id,
                statement=defect.statement,
                where=defect.where,
                class_=defect.class_,
                severity=defect.severity,
                evidence=defect.evidence,
            )
            for defect in labels.defects
        ),
        sides=tuple(_side(side, findings, key, scrub) for side, findings in sides.items()),
    )


def _side(side: str, findings: Findings, key: str, scrub: Scrub) -> BundleSide:
    if findings.findings is None:
        return BundleSide(side=side, findings=None, raw=scrub(findings.raw, key), note=RAW_NOTE)
    return BundleSide(side=side, findings=tuple(_finding(finding, key, scrub) for finding in findings.findings))


def _finding(finding: Finding, key: str, scrub: Scrub) -> Finding:
    return Finding(
        id=finding.id,
        statement=scrub(finding.statement, key),
        where=tuple(scrub(place, key) for place in finding.where),
        severity=finding.severity,
    )
