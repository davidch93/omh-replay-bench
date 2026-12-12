"""Which of a set's labelled defects a score counts, under that set's own policy and the maintainer's calls.

Every defect falls in exactly one bucket, decided in this order:

1. `excluded-fixer`: no commit that fixed it came from a source the policy counts.
2. `pre-existing`: its origin predates the PR, so a PR reviewer is not scored on it; it is reported apart.
3. A call, where one was made: `keep` puts it in `strict`, `drop` or `out` in `called-off`.
4. `strict` when the labeller found it unambiguous, else `lenient-only`.

A strict score counts the `STRICT` buckets and a lenient one the `LENIENT` buckets; a report prints both while they
differ. Both old kits' rules are this order: the first set's policy counts every fixer source, the second's only the
maintainer.
"""

from typing import Literal, get_args

from replay_bench.domain.model import Calls, Defect, LabelledCommit, LabelSet, Policy

type Bucket = Literal["strict", "lenient-only", "pre-existing", "excluded-fixer", "called-off"]

BUCKETS: tuple[Bucket, ...] = get_args(Bucket.__value__)
STRICT: tuple[Bucket, ...] = ("strict",)
LENIENT: tuple[Bucket, ...] = ("strict", "lenient-only")


def bucket(labels: LabelSet, defect: Defect, calls: Calls, policy: Policy) -> Bucket:
    """The bucket `defect`, one of `labels`' defects, falls in."""
    sources = {commit.source for abbreviation in defect.fixed_by if (commit := fixer(labels, abbreviation))}
    if sources.isdisjoint(policy.fixer_sources):
        return "excluded-fixer"
    if defect.origin == "pre-existing":
        return "pre-existing"
    match calls.get((labels.key, defect.id)):
        case "keep":
            return "strict"
        case "drop" | "out":
            return "called-off"
        case None:
            return "lenient-only" if defect.ambiguous else "strict"


def fixer(labels: LabelSet, abbreviation: str) -> LabelledCommit | None:
    """The one labelled commit whose oid starts with `abbreviation`, as a defect's `fixed_by` names it. None when no
    commit or more than one does: such a fixer counts for no source, and `checks.check_item` reports it."""
    named = [commit for commit in labels.commits if commit.oid.startswith(abbreviation)]
    return named[0] if len(named) == 1 else None
