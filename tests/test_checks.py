"""`domain.checks`: each rule a verdict can break is named when planted alone, and every problem is listed, not just
the first. The fixtures' verdict grades their bundle completely: side X holds findings, side Y a raw reply."""

import copy
from collections.abc import Callable
from pathlib import PurePath
from typing import Any

import pytest

from replay_bench.domain import checks, model, parse

type Load = Callable[[str], dict[str, Any]]
type Plant = Callable[[dict[str, Any]], None]

PATH = PurePath("verdict.json")


def problems(document: Load, plant: Plant) -> list[tuple[str, str]]:
    verdict = document("verdict.json")
    plant(verdict)
    found = checks.check_verdict(parse.parse_bundle(document("bundle.json"), PATH), parse.parse_verdict(verdict, PATH))
    return [(problem.rule, problem.where) for problem in found]


def side(verdict: dict[str, Any], name: str) -> dict[str, Any]:
    return next(entry for entry in verdict["sides"] if entry["side"] == name)


def grade(verdict: dict[str, Any], name: str, defect: str) -> dict[str, Any]:
    return next(entry for entry in side(verdict, name)["defects"] if entry["id"] == defect)


def extra(finding: str) -> dict[str, str]:
    return {"finding": finding, "note": "", "assessment": "unclear", "why": ""}


def copy_side(verdict: dict[str, Any], name: str, as_name: str) -> None:
    verdict["sides"].append(copy.deepcopy(side(verdict, name)) | {"side": as_name})


RULES: dict[str, tuple[Plant, str]] = {
    "side-missing": (lambda v: v["sides"].remove(side(v, "Y")), "Y"),
    "side-unknown": (lambda v: copy_side(v, "Y", "Z"), "Z"),
    "side-graded-twice": (lambda v: copy_side(v, "Y", "Y"), "Y"),
    "defect-ungraded": (lambda v: side(v, "X")["defects"].remove(grade(v, "X", "D2")), "X D2"),
    "defect-graded-twice": (lambda v: side(v, "X")["defects"].append(grade(v, "X", "D2")), "X D2"),
    "defect-unknown": (lambda v: side(v, "X")["defects"].append(grade(v, "X", "D2") | {"id": "D9"}), "X D9"),
    "finding-unknown": (lambda v: side(v, "X")["extra"].append(extra("F9")), "X F9"),
    "finding-unaccounted": (lambda v: side(v, "X")["extra"].pop(), "X F3"),
    "finding-cited-and-extra": (lambda v: grade(v, "X", "D1")["findings"].append("F2"), "X F2"),
    "finding-extra-twice": (lambda v: side(v, "X")["extra"].append(extra("F3")), "X F3"),
    "hit-cites-nothing": (lambda v: grade(v, "X", "D2").update(verdict="partial"), "X D2"),
    "miss-cites-findings": (lambda v: grade(v, "X", "D2")["findings"].append("F2"), "X D2"),
}


def test_a_verdict_that_grades_its_bundle_completely_has_no_problems(document: Load) -> None:
    assert problems(document, lambda _verdict: None) == []


@pytest.mark.parametrize(("rule", "plant", "where"), [(rule, *case) for rule, case in RULES.items()], ids=RULES.keys())
def test_each_rule_is_named_when_planted_alone(document: Load, rule: str, plant: Plant, where: str) -> None:
    assert problems(document, plant) == [(rule, where)]


def test_a_raw_side_is_matched_against_its_prose_so_no_finding_id_is_checked(document: Load) -> None:
    def cite_on_the_raw_side(verdict: dict[str, Any]) -> None:
        grade(verdict, "Y", "D1")["findings"].append("F1")
        side(verdict, "Y")["extra"].append(extra("F7"))

    assert problems(document, cite_on_the_raw_side) == []


def test_every_problem_is_listed_in_the_bundles_order(document: Load) -> None:
    def break_both_sides(verdict: dict[str, Any]) -> None:
        side(verdict, "Y")["defects"].clear()
        side(verdict, "X")["extra"].clear()

    assert problems(document, break_both_sides) == [
        ("finding-unaccounted", "X F2"),
        ("finding-unaccounted", "X F3"),
        ("defect-ungraded", "Y D1"),
        ("defect-ungraded", "Y D2"),
    ]


def test_a_problem_reads_as_where_rule_and_detail() -> None:
    problem = checks.Problem(rule="defect-ungraded", where="X D2", detail="the key holds it and no grade names it")

    assert str(problem) == "X D2: defect-ungraded: the key holds it and no grade names it"


def item_problems(document: Load, plant_labels: Plant, key: str = "widgets-12") -> list[tuple[str, str]]:
    labels = document("labels.json")
    plant_labels(labels)
    item = parse.parse_item(document("item.first-set.json"), PATH)
    return [(problem.rule, problem.where) for problem in checks.check_item(key, item, parse.parse_labels(labels, PATH))]


def test_an_item_whose_files_agree_has_no_problems(document: Load) -> None:
    assert item_problems(document, lambda _labels: None) == []


def test_files_naming_another_key_than_their_directory_are_each_named(document: Load) -> None:
    def rename(labels: dict[str, Any]) -> None:
        labels["key"] = "widgets-99"

    problems = item_problems(document, rename, key="widgets-13")

    assert problems == [("key-mismatch", "widgets-13"), ("key-mismatch", "widgets-13")]


def test_a_fixer_no_labelled_commit_holds_is_named(document: Load) -> None:
    def unknown_fixer(labels: dict[str, Any]) -> None:
        labels["defects"][1]["fixed_by"] = ["eeeeeeeeeeee"]

    assert item_problems(document, unknown_fixer) == [("fixer-unknown", "widgets-12 D2")]


def test_a_defect_no_commit_fixed_is_named(document: Load) -> None:
    def no_fixer(labels: dict[str, Any]) -> None:
        labels["defects"][1]["fixed_by"] = []

    assert item_problems(document, no_fixer) == [("fixer-unknown", "widgets-12 D2")]


@pytest.mark.parametrize("named", ["dddddddddddddddddddddddddddddddddddddddd", "ddddddd"], ids=["full", "short"])
def test_an_ask_that_names_a_labelled_fix_is_named(document: Load, named: str) -> None:
    item = document("item.first-set.json")
    item["quests"][0]["ask"] = f"Keep the last line. Landed as {named}."
    labels = parse.parse_labels(document("labels.json"), PATH)

    found = checks.check_item("widgets-12", parse.parse_item(item, PATH), labels)

    assert [(problem.rule, problem.where) for problem in found] == [("fix-in-ask", "widgets-12")]


def test_a_call_on_a_defect_no_label_holds_is_named(document: Load) -> None:
    labels = parse.parse_labels(document("labels.json"), PATH)
    calls: model.Calls = {("widgets-12", "D2"): "keep", ("widgets-12", "D9"): "drop", ("widgets-99", "D1"): "out"}

    found = checks.check_calls(calls, [labels])

    assert [(problem.rule, problem.where) for problem in found] == [
        ("call-unknown", "widgets-12 D9"),
        ("call-unknown", "widgets-99 D1"),
    ]


def test_a_key_in_two_sets_is_named_with_both_sets() -> None:
    found = checks.check_unique_keys({"first": ["a-1", "a-2"], "second": ["b-1", "a-2"], "third": ["a-1"]})

    assert [str(problem) for problem in found] == [
        "a-2: key-in-two-sets: in sets first and second",
        "a-1: key-in-two-sets: in sets first and third",
    ]
