"""Refuse field content in this repo: the check behind the `field-guard` pre-commit hooks and `bench guard`.

A leak is caught by the marks it carries, not by guessing at intent. A copied transcript or brief names absolute home
paths, a copied path names the corpora directory, and field repos and hosts go by internal names. The first two marks
are built in. The names come only from the maintainer's config, so the list that guards them never enters the repo
either. What is scanned is what git records: a file's bytes, a symlink's target path, a commit message's text.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

ALLOW_MARK = re.compile(r"#\s*field-guard:\s*allow\s+\S")
"""Exempts the line it sits on. The text after `allow` is the reason; a mark with none exempts nothing."""

SCISSORS = re.compile(r"^\S+ -{24} >8 -{24}$", re.MULTILINE)
"""git's cut line in a commit message file. `git commit -v` writes it above the staged diff and records nothing from it
on, so a commit that deletes a leaked line would otherwise be refused for the line it deletes. A message given with
`-m` or `-F` keeps a hand-written cut line and all below it, unscanned: writing one bypasses the guard."""


@dataclass(frozen=True, slots=True)
class Rule:
    """One mark of field content: `name` labels it in the report, `pattern` finds it within a line."""

    name: str
    pattern: re.Pattern[str]


@dataclass(frozen=True, slots=True)
class Hit:
    """A rule that matched on one line of one file. `line` counts from 1, as editors do."""

    path: str
    line: int
    rule: str
    match: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.rule}: {self.match!r}"


BUILTIN_RULES: tuple[Rule, ...] = (
    # A username never holds `<`, so prose naming the shape (`/Users/<name>/`) passes. No trailing `/` is required: a
    # host store records a session opened at home as the bare home directory.
    Rule("home path", re.compile(r"/(?:Users|home)/[A-Za-z0-9._-]+")),
    Rule("corpora directory", re.compile(r"omh-field-corpora", re.IGNORECASE)),  # field-guard: allow the rule itself
)


def config_rules(patterns: Iterable[re.Pattern[str]]) -> tuple[Rule, ...]:
    """Turn the config's `[guard] patterns` into rules, each named by its source so a hit points at its config line."""
    return tuple(Rule(f"config pattern {pattern.pattern!r}", pattern) for pattern in patterns)


def scan_text(path: str, text: str, rules: Iterable[Rule]) -> list[Hit]:
    """Every rule matching each line that carries no allow mark, in line order.

    Lines split on `\\n` alone, so a reported line number is the one an editor shows.
    """
    rules = tuple(rules)
    hits: list[Hit] = []
    for number, line in enumerate(text.split("\n"), start=1):
        if ALLOW_MARK.search(line):
            continue
        for rule in rules:
            if found := rule.pattern.search(line):
                hits.append(Hit(path, number, rule.name, found.group()))
    return hits


def scan_file(path: Path, rules: Iterable[Rule]) -> list[Hit]:
    """Scan what git stores for a staged path: a symlink's target path, never the file it points at, or else the
    file's bytes as UTF-8. A byte that is not UTF-8 decodes to U+FFFD, so a binary is scanned, not skipped.

    Raises:
        OSError: the file cannot be read.
    """
    if path.is_symlink():
        return scan_text(str(path), str(path.readlink()), rules)
    return scan_text(str(path), _read(path), rules)


def scan_commit_message(path: Path, rules: Iterable[Rule]) -> list[Hit]:
    """Scan a commit message file up to git's scissors line, which only a message file may use to end its scan.

    Raises:
        OSError: the file cannot be read.
    """
    text = _read(path)
    if cut := SCISSORS.search(text):
        text = text[: cut.start()]
    return scan_text(str(path), text, rules)


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8", errors="replace")
