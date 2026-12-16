"""`domain.policy`: the bucket each labelled defect falls in, in the order the module states, under three policies:
every fixer source counted, only the maintainer's, or only the maintainer's on what the diff shows."""

import dataclasses
from typing import Any

import pytest

from replay_bench.domain import model, policy

MAINTAINER_OID = "a" * 40
QA_OID = "b" * 40
TWIN_OID = "a" * 12 + "c" * 28
"""Shares its first 12 characters with `MAINTAINER_OID`, so that abbreviation names two commits."""

EVERY_FIXER = model.Policy(fixer_sources=("maintainer", "omh-qa"), detectable_from=model.DETECTABLE_FROM)
MAINTAINER_ONLY = model.Policy(fixer_sources=("maintainer",), detectable_from=model.DETECTABLE_FROM)
DIFF_ONLY = model.Policy(fixer_sources=("maintainer",), detectable_from=("diff",))

DEFECT = model.Defect(
    id="D1",
    statement="",
    where=(),
    class_="behaviour",
    severity="medium",
    detectable_from="diff",
    origin="introduced",
    fixed_by=(MAINTAINER_OID[:12],),
    evidence="",
    ambiguous=False,
    ambiguity="",
)


def labels(*commits: tuple[str, model.CommitSource]) -> model.LabelSet:
    return model.LabelSet(
        key="widgets-12",
        labeler="",
        commits=tuple(
            model.LabelledCommit(oid=oid, source=source, kind="defect-fix", note="") for oid, source in commits
        ),
        defects=(DEFECT,),
    )


LABELS = labels((MAINTAINER_OID, "maintainer"), (QA_OID, "omh-qa"))


@pytest.mark.parametrize(
    ("change", "call", "rule", "expected"),
    [
        ({}, None, MAINTAINER_ONLY, "strict"),
        ({"origin": "carried"}, None, MAINTAINER_ONLY, "strict"),
        ({"ambiguous": True}, None, MAINTAINER_ONLY, "lenient-only"),
        ({"ambiguous": True}, "keep", MAINTAINER_ONLY, "strict"),
        ({"ambiguous": True}, "drop", MAINTAINER_ONLY, "called-off"),
        ({"ambiguous": True}, "out", MAINTAINER_ONLY, "called-off"),
        ({"origin": "pre-existing"}, None, MAINTAINER_ONLY, "pre-existing"),
        ({"origin": "pre-existing"}, "keep", MAINTAINER_ONLY, "pre-existing"),
        ({"fixed_by": (QA_OID[:12],)}, None, MAINTAINER_ONLY, "excluded-fixer"),
        ({"fixed_by": (QA_OID[:12],), "origin": "pre-existing"}, None, MAINTAINER_ONLY, "excluded-fixer"),
        ({"fixed_by": (QA_OID[:12],)}, None, EVERY_FIXER, "strict"),
        ({"fixed_by": (QA_OID[:12], MAINTAINER_OID[:12])}, None, MAINTAINER_ONLY, "strict"),
        ({"fixed_by": ("f" * 12,)}, None, EVERY_FIXER, "excluded-fixer"),
        ({}, None, DIFF_ONLY, "strict"),
        ({"detectable_from": "tree"}, None, DIFF_ONLY, "out-of-view"),
        ({"detectable_from": "tree", "ambiguous": True}, "keep", DIFF_ONLY, "out-of-view"),
        ({"detectable_from": "tree", "origin": "pre-existing"}, None, DIFF_ONLY, "pre-existing"),
    ],
    ids=[
        "unambiguous",
        "carried",
        "ambiguous-uncalled",
        "called-keep",
        "called-drop",
        "called-out",
        "pre-existing",
        "pre-existing-called-keep",
        "fixed-only-by-an-excluded-source",
        "the-fixer-decides-before-the-origin",
        "every-source-counted",
        "one-counted-fixer-is-enough",
        "a-fixer-no-commit-holds",
        "in-the-policys-view",
        "out-of-its-view",
        "out-of-its-view-called-keep",
        "the-origin-decides-before-the-view",
    ],
)
def test_a_defect_falls_in_the_bucket_its_policy_and_call_give(
    change: dict[str, Any], call: model.Call | None, rule: model.Policy, expected: policy.Bucket
) -> None:
    defect = dataclasses.replace(DEFECT, **change)
    calls = {("widgets-12", "D1"): call} if call else {}

    assert policy.bucket(LABELS, defect, calls, rule) == expected


def test_an_abbreviation_two_commits_share_names_no_fixer() -> None:
    twins = labels((MAINTAINER_OID, "maintainer"), (TWIN_OID, "maintainer"))

    assert policy.fixer(twins, MAINTAINER_OID[:12]) is None
    assert policy.bucket(twins, DEFECT, {}, EVERY_FIXER) == "excluded-fixer"
