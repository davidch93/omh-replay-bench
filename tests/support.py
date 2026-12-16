"""What the tests share beside their fixtures: a synthetic kit builder and the seeds that write it into the data root,
file writers, `bench` run in process, and the machine and round helpers of the `bench match` tests.

`conftest.py` builds its fixtures from these. `pyproject.toml` puts this directory on the import path, so a test module
imports this one by name.
"""

import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from replay_bench import cli
from replay_bench.adapters import store
from replay_bench.cli import common
from replay_bench.domain.model import (
    CALLS,
    COMMIT_SOURCES,
    DETECTABLE_FROM,
    Applied,
    Call,
    OmhCommit,
    Policy,
    RunFacts,
    RunManifest,
    RunSet,
)
from replay_bench.domain.parse import parse_match

FIXTURES = Path(__file__).parent / "fixtures"
FAKE_OPENCODE = Path(__file__).parent / "fake_opencode.py"
FAKE_BUN = Path(__file__).parent / "fake_bun.py"
FAKE_CLAUDE = Path(__file__).parent / "fake_claude.py"
RUNS = ("alpha-run", "beta-run")
"""Run names no synthetic text holds by chance, so a scrub of them changes nothing else."""

OPENCODE = "2.5.1"
PROVIDER = "example-gateway"
PIN = f"{PROVIDER}/model-large#high"
PLANTED_KEY = "sk-planted-0123456789abcdef0123456789"
"""The one key `bench host up` may take: the pinned provider's active API-key row's."""
OTHER_KEYS = ("sk-inactive-0123456789abcdef", "sk-other-provider-0123456789abcdef")
"""Keys of live rows a host never takes: an inactive row of the same provider, and another provider's active one."""

CLAUDE_PIN = "claude-agent/sonnet"
PLANTED_TOKEN = "planted-setup-token-0123456789abcdef"
"""The setup token `Machine.on_claude` saves for a host on the maintainer's Claude subscription."""

CREDENTIAL_TABLE = """CREATE TABLE `credential` (
  `id` text PRIMARY KEY, `integration_id` text, `label` text NOT NULL, `value` text NOT NULL,
  `connector_id` text, `method_id` text, `active` integer, `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL
)"""


def arm_text(commit: str) -> str:
    """The machine's arm, on omh commit `commit`."""
    return f"""\
name = "example"
role = "reviewer"
brief = "blind"

[host]
opencode = "{OPENCODE}"

[omh]
commit = "{commit}"

[omh.options]
budgets = {{ ceilingUSD = 20 }}

[model]
pin = "{PIN}"

[limits]
timeout_s = 60
budget_usd = 1
"""


type Load = Callable[[str], dict[str, Any]]
type Snapshot = dict[str, tuple[str, int]]

# Git without the maintainer's own config, so a hook path or signing rule there cannot change what a test builds.
GIT_ENV = {
    "PATH": os.environ.get("PATH", os.defpath),
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}

ANY_FIXER = Policy(fixer_sources=COMMIT_SOURCES, detectable_from=DETECTABLE_FROM)
"""A set's policy under which a fix counts whoever made it, and whatever it takes to find the defect."""
MAINTAINER_ONLY = Policy(fixer_sources=("maintainer",), detectable_from=DETECTABLE_FROM)
"""A set's policy under which only the maintainer's fixes count."""
SEEDED = date(2026, 11, 29)
"""The day each seeded set, run and grade records."""
SEED_ROUND = "seeded"
"""The round `seeded` grades its runs in, which no `bench match prep` made."""
SEED_FACTS = RunFacts(
    arm="/arms/example.toml",
    arm_sha256="a" * 64,
    role="reviewer",
    brief="blind",
    host="example",
    opencode=OPENCODE,
    omh=OmhCommit(commit="e" * 40),
    config_sha256="c" * 64,
    agent="reviewer",
    model=PIN,
    system_sha256="d" * 64,
    tool_commit=None,
    started=SEEDED,
)
"""What each seeded run records it ran on: one configuration, so seeded runs pool on a side of a compare."""
SEED_GRADES = Applied(matchers=("seed-1", "seed-2"), applied=SEEDED, settled=0, unsettled=0)
"""How each seeded run's grades record they were applied."""


@dataclass(frozen=True, slots=True)
class Repo:
    """A bare clone whose one branch holds four commits, each the child of the one before: the two an item names,
    `base` and `head`, then the maintainer's `fix` and OMH QA's, `qa_fix`."""

    path: Path
    base: str
    head: str
    fix: str
    qa_fix: str


@dataclass(frozen=True, slots=True)
class Kit:
    """A test's answer key and its runs' replies, staged outside the data root, which starts with only its bare clone.
    A test adds the items and replies it needs; `seed_set` and `seed_run` then write them into the data root."""

    path: Path
    repo: Repo
    document: Load
    calls: dict[tuple[str, str], Call] = field(default_factory=dict)
    """The maintainer's calls on ambiguous defects, by item key and defect id."""

    def labels(self) -> dict[str, Any]:
        """The `labels.json` fixture, its one fix the clone's `fix`."""
        labels = self.document("labels.json")
        labels["commits"][0]["oid"] = self.repo.fix
        for defect in labels["defects"]:
            defect["fixed_by"] = [self.repo.fix[:12]]
        return labels

    def defect(self, defect_id: str, **changes: object) -> dict[str, Any]:
        """A labelled defect: by default unambiguous, introduced, and fixed by the maintainer, so strict."""
        return self.labels()["defects"][0] | {"id": defect_id} | changes

    def item(self, key: str, defects: list[dict[str, Any]], calls: Mapping[str, str] | None = None) -> None:
        """Item `key`, labelled with `defects`, and the maintainer's `calls` on them by defect id."""
        item = self.document("item.first-set.json") | {"key": key, "pre_review_head": self.repo.head}
        item["fetch"]["base"] = self.repo.base
        write_item(self.path / "items" / key, item, self.labels() | {"key": key, "defects": defects})
        for defect_id, call in (calls or {}).items():
            self.calls[key, defect_id] = next(option for option in CALLS if option == call)

    def reply(self, run: str, key: str, grades: Mapping[str, str], **recorded: object) -> None:
        """Run `run`'s reply on `key`, and its grades: one finding cited by each defect `grades` hits or reaches in
        part, and one more listed as an extra. `recorded` adds to or replaces fields of the findings file."""
        reached = [defect_id for defect_id, grade in grades.items() if grade != "miss"]
        findings = [_finding(f"F{number}") for number in range(1, len(reached) + 2)]
        cited = dict(zip(reached, findings, strict=False))
        match = {
            "defects": [
                {"id": defect_id, "verdict": grade, "findings": [cited[defect_id]["id"]] if defect_id in cited else []}
                | {"note": ""}
                for defect_id, grade in grades.items()
            ],
            "extra": [{"finding": findings[-1]["id"], "note": "", "assessment": "likely-real", "why": ""}],
        }
        replied = {"outcome": "ok", "findings": findings, "cost_usd": 0.5, "steps": 10} | recorded
        write_run(self.path / "runs" / run, key, replied, match)

    def unscored(self, run: str, key: str, outcome: str) -> None:
        """Run `run`'s item `key`, ended in `outcome` with nothing to grade."""
        write_run(self.path / "runs" / run, key, {"outcome": outcome, "raw": "", "cost_usd": 0.25, "steps": 3}, None)


def write_item(directory: Path, item: dict[str, Any], labels: dict[str, Any]) -> None:
    """An item directory as a set lays one out."""
    write_json(directory / "item.json", item)
    write_json(directory / "labels.json", labels)


def write_run(directory: Path, key: str, findings: dict[str, Any], match: dict[str, Any] | None) -> None:
    """One item of a staged run: its findings, its grades where it has any, and the brief and events a run keeps."""
    write_json(directory / f"{key}.findings.json", findings)
    (directory / f"{key}.events.jsonl").write_text('{"type": "step_finish"}\n', encoding="utf-8")
    (directory / f"{key}.prompt.md").write_text("Review the change.\n", encoding="utf-8")
    if match is not None:
        write_json(directory / f"{key}.match.json", match)


def seed_set(kit: Kit, set_id: str = "first", policy: Policy = ANY_FIXER) -> store.Imported:
    """Write `kit`'s items, the clone they name and its calls as set `set_id`, through the store's set writer."""
    copies = (store.Copy(PurePosixPath(name), kit.path / name) for name in (store.ITEMS, store.REPOS))
    plan = store.SetPlan(
        kind="test",
        source=kit.path,
        description="A test's set.",
        policy=policy,
        calls=dict(kit.calls),
        copies=tuple(copies),
    )
    return store.import_set(_data_root(), set_id, plan, SEEDED)


def seed_run(
    kit: Kit, run: str, round_id: str, *, sets: Sequence[str] = ("first",), step_bound: int | None = None
) -> None:
    """Write `kit`'s run `run` on `sets` as `bench run` records one, on `SEED_FACTS`, each item's files as the kit holds
    them; and its grades in round `round_id` as `bench match apply` writes them. A run seeded already is only graded
    again, in `round_id`."""
    root = _data_root()
    staged = kit.path / "runs" / run
    if not (store.run_path(root, run) / store.MANIFEST_FILE).is_file():
        covered = []
        for set_id in sets:
            reading = store.read_set(root, set_id)
            assert reading.info is not None
            covered.append(RunSet(id=set_id, content_hash=store.content_hash(reading.path, reading.info.policy)))
        directory = store.begin_run(
            root, run, RunManifest(sets=tuple(covered), facts=SEED_FACTS, step_bound=step_bound)
        )
        for path in sorted(staged.iterdir()) if staged.is_dir() else []:
            if not path.name.endswith(store.MATCH_SUFFIX):
                shutil.copy(path, directory / path.name)
    matches = {
        path.name.removesuffix(store.MATCH_SUFFIX): parse_match(store.load_json(path), path)
        for path in sorted(staged.glob(f"*{store.MATCH_SUFFIX}"))
    }
    store.apply_round(root, round_id, {run: matches}, SEED_GRADES)


def seeded(kit: Kit, runs: Sequence[str] = RUNS) -> None:
    """Seed `kit` as set `first`, and each of `runs` on it graded in round `seeded`."""
    seed_set(kit)
    for run in runs:
        seed_run(kit, run, SEED_ROUND)


def _data_root() -> Path:
    root = common.data_root()
    assert root is not None, "a seed needs a config that names the data root"
    return root


def _finding(finding_id: str) -> dict[str, Any]:
    return {"id": finding_id, "statement": "A defect.", "where": ["a.txt:1"], "severity": "low"}


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2), encoding="utf-8")


def git(*args: str) -> str:
    done = subprocess.run(["git", *args], env=GIT_ENV, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def bench(*argv: str | Path) -> int:
    return cli.main([str(arg) for arg in argv])


def install_claude(directory: Path) -> None:
    """Install `tests/fake_claude.py` as `claude` in `directory`, grading every defect `hit` until its
    `fake-claude.json` plants otherwise. A test puts `directory` first on `PATH`."""
    directory.mkdir(parents=True, exist_ok=True)
    binary = directory / "claude"
    binary.write_text(f"#!{sys.executable} -I\n" + FAKE_CLAUDE.read_text(encoding="utf-8"), encoding="utf-8")
    binary.chmod(0o755)
    write_json(directory / "fake-claude.json", {})


def fakes(under: Path, command: str = "/bin/opencode-host ") -> list[int]:
    """Every process running a host CLI of a home below `under`: its server, and any `run` client."""
    listed = subprocess.run(["ps", "-ax", "-ww", "-o", "pid=,command="], capture_output=True, text=True, check=True)
    rows = [line.strip().split(" ", 1) for line in listed.stdout.splitlines()]
    return [int(pid) for pid, line in rows if f"{under}/" in line and command in line]


def snapshot(root: Path) -> Snapshot:
    """Every file under `root`, by path, with its sha256 and mtime."""
    return {
        str(path.relative_to(root)): (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def files_under(root: Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def edit_json(path: Path, change: Callable[[Any], object]) -> None:
    value = json.loads(path.read_text(encoding="utf-8"))
    change(value)
    path.write_text(json.dumps(value), encoding="utf-8")


@dataclass(frozen=True, slots=True)
class OmhClone:
    """A synthetic local clone of omh, as `[host] omh_repo` names one: two commits, each holding the plugin package
    an omh v0 tree holds, beside a work tree that holds what neither commit does. Never changed once built."""

    path: Path
    commits: tuple[str, str]
    """The first commit, which the machine's arm pins, then a later one."""


def make_omh_clone(path: Path) -> OmhClone:
    git("init", "-q", "-b", "main", str(path))
    files = {
        "package.json": '{"name": "omh", "private": true, "workspaces": ["packages/*"]}\n',
        "bun.lock": '{"lockfileVersion": 1}\n',
        "packages/opencode2/package.json": '{"name": "@omh/opencode2", "exports": {".": "./src/index.ts"}}\n',
    }
    commits: list[str] = []
    for name in ("first", "second"):
        for relative, text in files.items() | {("packages/opencode2/src/index.ts", f'export const AT = "{name}";\n')}:
            (path / relative).parent.mkdir(parents=True, exist_ok=True)
            (path / relative).write_text(text, encoding="utf-8")
        git("-C", str(path), "add", "-A")
        git("-C", str(path), "commit", "-q", "-m", name)
        commits.append(git("-C", str(path), "rev-parse", "HEAD"))
    (path / "packages" / "opencode2" / "src" / "index.ts").write_text('export const AT = "uncommitted";\n')
    (path / "scratch.txt").write_text("not committed\n", encoding="utf-8")
    return OmhClone(path=path, commits=(commits[0], commits[1]))


@dataclass(frozen=True, slots=True)
class Machine:
    """A maintainer's machine as the host commands see it, all under one temporary directory: a config, a live store
    holding the planted key beside rows a host never takes, a local omh clone, a config base, an arm on the clone's
    first commit, the fake CLI staged where `bench host up` looks for its version, and a fake `bun`, which the
    `machine` fixture puts first on `PATH`."""

    root: Path
    hosts: Path
    live_store: Path
    arm: Path
    omh: OmhClone

    @property
    def bun(self) -> Path:
        """The directory that holds the fake `bun`, and the fake `claude` once `on_claude` has run."""
        return self.root / "bun-bin"

    @property
    def token(self) -> Path:
        """The file `on_claude` saves the setup token in."""
        return self.root / "claude-token"

    def on_critic(self) -> None:
        """Make the machine's arm a critic's: briefed by its omh commit, with no OMH options."""
        text = (
            self.arm.read_text(encoding="utf-8").replace('"reviewer"', '"critic"').replace('"blind"', '"critic-brief"')
        )
        start, end = text.index("[omh.options]"), text.index("[model]")
        self.arm.write_text(text[:start] + text[end:], encoding="utf-8")

    def on_quest(self) -> None:
        """Make the machine's arm a quest's, on its omh commit."""
        text = self.arm.read_text(encoding="utf-8").replace('"reviewer"', '"quest"').replace('"blind"', '"ask"')
        self.arm.write_text(text, encoding="utf-8")

    def on_claude(self) -> None:
        """Move the machine's arm to the maintainer's Claude subscription: its pin, the setup token's file, the config
        that names it, and a fake `claude` on `PATH`."""
        self.arm.write_text(self.arm.read_text(encoding="utf-8").replace(PIN, CLAUDE_PIN), encoding="utf-8")
        self.token.write_text(PLANTED_TOKEN + "\n", encoding="utf-8")
        self.token.chmod(0o600)
        install_claude(self.bun)
        self.config(claude_token=str(self.token))

    def bun_calls(self) -> list[dict[str, Any]]:
        """Each call of the fake `bun`, in order."""
        calls = self.bun / "calls.jsonl"
        if not calls.exists():
            return []
        return [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()]

    def fail_bun(self, code: int = 1) -> None:
        write_json(self.bun / "fake-bun.json", {"exit": code})

    def home(self, name: str = "example") -> Path:
        return self.hosts / name

    def fake(self, **settings: object) -> None:
        """Plant what the fake CLI serves, as `tests/fake_opencode.py` reads it."""
        binary = self.hosts / ".cli" / OPENCODE / "node_modules" / "@opencode" / "cli-fake" / "bin" / "opencode"
        write_json(binary.with_name("fake.json"), {"version": OPENCODE} | settings)

    def unstage_cli(self) -> Path:
        """Take the fake CLI out of where `bench host up` looks for its version, as on a machine that never staged it,
        and return the package, which the fake `bun` can be planted to install."""
        staged = self.hosts / ".cli" / OPENCODE
        package = self.root / "cli-fake"
        (staged / "node_modules" / "@opencode" / "cli-fake").rename(package)
        shutil.rmtree(staged)
        return package

    @property
    def field_root(self) -> Path:
        """The config's one field root: where the maintainer's field repos would be checked out."""
        return self.root / "field"

    def config(self, *, hosts_root: str | None = None, booked_zero: tuple[str, ...] = (), **host: object) -> None:
        """Rewrite the config, with `hosts_root` in place of the machine's, the providers `booked_zero` books at $0,
        and `host` replacing or adding `[host]` keys, or with None leaving one out. Each pinned model's list price is
        $1 a million tokens of each kind."""
        root = self.root
        keys: dict[str, object] = {
            "base": str(root / "base.json"),
            "omh_repo": str(self.omh.path),
            "store": str(self.live_store),
            "tools": ["git"],
        } | host
        lines = [
            "[roots]",
            f"data = {json.dumps(str(root / 'data'))}",
            f"hosts = {json.dumps(hosts_root or str(self.hosts))}",
            "[guard]",
            "patterns = []",
            "[host]",
            *(f"{key} = {json.dumps(value)}" for key, value in keys.items() if value is not None),
            "[host.env]",
            f"BENCH_SHARED_CACHE = {json.dumps(str(root / 'shared-cache'))}",
            "[fields]",
            f"roots = [{json.dumps(str(self.field_root))}]",
            "[prices]",
            *(
                f'"{pin.split("#")[0]}" = {{ input = 1, output = 1, cache_read = 1, cache_write = 1 }}'
                for pin in (PIN, CLAUDE_PIN)
            ),
            "[providers]",
            f"booked_zero = {json.dumps(list(booked_zero))}",
        ]
        path = root / "xdg-config" / "omh-replay-bench" / "config.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def make_machine(root: Path, omh: OmhClone) -> Machine:
    machine = Machine(
        root=root,
        hosts=root / "state" / "hosts",
        live_store=root / "live" / "opencode.db",
        arm=root / "arm.toml",
        omh=omh,
    )
    machine.arm.write_text(arm_text(omh.commits[0]), encoding="utf-8")
    write_json(root / "base.json", {"providers": {PROVIDER: {"name": "Example"}}, "model": f"{PROVIDER}/model-small"})
    machine.bun.mkdir()
    (machine.bun / "bun").write_text(f"#!{sys.executable} -I\n" + FAKE_BUN.read_text(encoding="utf-8"), "utf-8")
    (machine.bun / "bun").chmod(0o755)
    write_live_store(machine.live_store)
    binary = machine.hosts / ".cli" / OPENCODE / "node_modules" / "@opencode" / "cli-fake" / "bin" / "opencode"
    binary.parent.mkdir(parents=True)
    binary.write_text(f"#!{sys.executable} -I\n" + FAKE_OPENCODE.read_text(encoding="utf-8"), encoding="utf-8")
    binary.chmod(0o755)
    machine.fake()
    machine.config()
    return machine


def write_live_store(path: Path) -> None:
    """A store in the live service's shape, closed as a stopped service leaves it: in WAL mode, with no `-wal`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        ("cred_taken", PROVIDER, 1, {"type": "key", "key": PLANTED_KEY}),
        ("cred_inactive", PROVIDER, 0, {"type": "key", "key": OTHER_KEYS[0]}),
        ("cred_oauth", PROVIDER, 1, {"type": "oauth", "refresh": "r", "access": "a", "expires": 1}),
        ("cred_other", "other-provider", 1, {"type": "key", "key": OTHER_KEYS[1]}),
        ("cred_claude", "claude-agent", 1, {"type": "external", "methodID": "claude-login"}),
    ]
    with contextlib.closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute(CREDENTIAL_TABLE)
        connection.executemany(
            "INSERT INTO credential VALUES (?, ?, ?, ?, NULL, NULL, ?, 1, 1)",
            [(row_id, integration, row_id, json.dumps(value), active) for row_id, integration, active, value in rows],
        )
        connection.commit()


def holding_the_token(root: Path) -> list[str]:
    """The files below `root` that hold the planted setup token, each by its path there."""
    files = [path for path in root.rglob("*") if path.is_file() and not path.is_symlink()]
    return sorted(str(path.relative_to(root)) for path in files if PLANTED_TOKEN.encode() in path.read_bytes())


def store_files(store: Path) -> dict[str, bytes]:
    """A store's database, `-wal` and `-shm` files, by name, as they are on disk now."""
    return {
        path.name: path.read_bytes() for suffix in ("", "-wal", "-shm") if (path := Path(f"{store}{suffix}")).is_file()
    }


@dataclass(frozen=True, slots=True)
class Roots:
    """A machine for `bench match`: its data, keys and match roots, all under the test's directory, and the fake
    Claude Code first on `PATH`."""

    data: Path
    keys: Path
    match: Path
    fake: Path

    def plant(self, **models: dict[str, Any]) -> None:
        """What the fake does on each model, as `tests/fake_claude.py` reads it."""
        write_json(self.fake / "fake-claude.json", models)

    def calls(self) -> list[dict[str, Any]]:
        log = self.fake / "fake-claude.jsonl"
        if not log.is_file():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    def round(self, round_id: str = "m") -> Path:
        return self.data / "rounds" / round_id

    def bundle(self, key: str, round_id: str = "m") -> dict[str, Any]:
        return json.loads((self.round(round_id) / "bundles" / f"{key}.bundle.json").read_text(encoding="utf-8"))

    def verdict(self, matcher: str, key: str, round_id: str = "m") -> Path:
        return self.round(round_id) / "verdicts" / matcher / f"{key}.verdict.json"


def prep(*extra: str, round_id: str = "m") -> int:
    return bench("match", "prep", round_id, "--runs", *RUNS, "--seed", "7", *extra)


def grade(*extra: str, round_id: str = "m", model: str = "fake") -> int:
    return bench("match", "grade", round_id, "--model", model, "--budget", "5", *extra)


def by_hand(roots: Roots, matcher: str, key: str, grades: dict[str, str] | None = None, **change: object) -> None:
    """Matcher `matcher`'s verdict on `key`, written as a person would: on every side, each defect graded as `grades`
    says (hit by default), a hit or a partial citing the side's first finding, and every other finding an extra."""
    bundle = roots.bundle(key)
    sides = []
    for side in bundle["sides"]:
        ids = [finding["id"] for finding in side.get("findings") or []]
        defects = []
        for defect in bundle["defects"]:
            verdict = (grades or {}).get(defect["id"], "hit") if ids else "miss"
            cites = ids[:1] if verdict != "miss" else []
            defects.append({"id": defect["id"], "verdict": verdict, "findings": cites, "note": "by hand"})
        cited = {cite for entry in defects for cite in entry["findings"]}
        extra = [{"finding": f, "note": "", "assessment": "likely-real", "why": ""} for f in ids if f not in cited]
        sides.append({"side": side["side"], "defects": defects, "extra": extra} | change)
    write_json(roots.verdict(matcher, key), {"sides": sides})


def report(capsys: pytest.CaptureFixture[str], *argv: str, code: int = cli.Exit.OK) -> dict[str, Any]:
    capsys.readouterr()
    assert bench(*argv, "--json") == code
    return json.loads(capsys.readouterr().out)
