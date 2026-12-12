"""What two or more `bench` command modules use: the exit codes and errors a command ends on, and the config, host,
set and output helpers they share. A helper that one command alone uses lives in that command's module.
"""

import argparse
import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from enum import IntEnum
from pathlib import Path

from replay_bench import config, report
from replay_bench.adapters import git, host, proc, store
from replay_bench.domain import host as host_rules
from replay_bench.domain import policy
from replay_bench.domain.checks import Problem
from replay_bench.domain.model import Arm, HostRecord, JsonValue, OmhBundle, OmhRelease, Served
from replay_bench.domain.parse import NAME, NAME_SHAPE, FormatError, parse_host_base

log = logging.getLogger(__name__)

type Commands = argparse._SubParsersAction[argparse.ArgumentParser]
type Found = list[tuple[str, Problem]]
"""Problems, each beside what it is in: a set, a run or a round."""


class UsageError(Exception):
    """A command whose arguments name nothing it can read: a round a run was not graded in, a set a run does not
    cover, or a choice the command will not make on its own."""


class Exit(IntEnum):
    """The exit codes a command returns."""

    OK = 0
    FOUND = 1
    USAGE = 2
    REFUSED = 3


class Ended(Exception):
    """A command that ends before it does anything: why, which it logs; the lines it prints; and its exit code."""

    def __init__(self, code: Exit, summary: str, lines: Sequence[str] = ()) -> None:
        super().__init__(summary)
        self.code = code
        self.lines = tuple(lines)


def count(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number < 1:
        raise argparse.ArgumentTypeError(f"{value!r} is not a whole number of 1 or more")
    return number


def load_config() -> config.Config | None:
    """The config, or every default with none; None, logged, when the config is unusable."""
    try:
        loaded = config.load(config.config_path())
    except config.ConfigError as error:
        log.error("%s", error)
        return None
    return loaded or config.defaults()


def data_root() -> Path | None:
    """The configured data root, or the default with no config; None, logged, when the config is unusable."""
    loaded = load_config()
    return None if loaded is None else loaded.data_root


def hosts_root_refusal(loaded: config.Config) -> str | None:
    return host_rules.hosts_root_refusal(
        loaded.hosts_root.resolve(),
        loaded.data_root.resolve(),
        config.CORPORA,
        [root.resolve() for root in loaded.field_roots],
    )


def host_home(loaded: config.Config, name: str) -> host.Home:
    """The home of host `name`.

    Raises:
        UsageError: `name` is not a host's name, so it could make a path outside the hosts root for `--purge` to
            remove.
    """
    if not NAME.fullmatch(name):
        raise UsageError(f"{name!r} cannot be a host's name: it must be {NAME_SHAPE}")
    return host.home(loaded.hosts_root, name)


def host_base(settings: config.HostConfig, arm: Arm) -> tuple[Mapping[str, JsonValue], str]:
    """The config base a host for `arm` is built on, and its file's sha256.

    Raises:
        UsageError: the config names no base, its base file is unusable, or it names no OMH package for a release
            arm.
    """
    if settings.base is None:
        raise UsageError("the config names no [host] base: the JSON file every host's opencode.jsonc is built on")
    if isinstance(arm.omh, OmhRelease) and settings.omh_package is None:
        raise UsageError(f"arm {arm.name} loads OMH {arm.omh.version}: name OMH's npm package, [host] omh_package")
    try:
        base_bytes = settings.base.read_bytes()
        base = parse_host_base(store.load_json(settings.base), settings.base)
    except (FormatError, OSError) as error:
        raise UsageError(str(error)) from error
    return base, hashlib.sha256(base_bytes).hexdigest()


def served_check(
    settings: config.HostConfig, arm: Arm, home: host.Home, record: HostRecord, base: Mapping[str, JsonValue]
) -> tuple[Served, list[Problem]]:
    """What the host at `home` serves, and the problems `host_rules.served_problems` finds in it against `arm` and the
    `opencode.jsonc` the arm builds on `base` now.

    Raises:
        host.HostError, proc.ProcError: as `host.served` raises them.
    """
    config_now = hashlib.sha256(host.config_of(home, arm, base, settings.omh_package)).hexdigest()
    served = host.served(home, record, settings.env)
    bundle_now = None
    if isinstance(arm.omh, OmhBundle) and Path(arm.omh.dist).is_dir():
        bundle_now = host.tree_hash(Path(arm.omh.dist))
    problems = host_rules.served_problems(
        arm, record, served, host=home.name, bundle_dir=str(home.bundle), bundle_now=bundle_now, config_now=config_now
    )
    return served, problems


def tool_commit(command: str) -> str | None:
    """This tool's own commit where it runs from a git checkout, so what `command` writes names the engine that wrote
    it; None elsewhere, or with a warning under `command` where git cannot run."""
    try:
        return git.head_commit(Path(__file__).parent)
    except proc.ProcError as error:
        log.warning("%s: this tool's commit is not recorded: %s", command, error)
        return None


def covered_sets(runs: Sequence[store.RunReading]) -> dict[str, list[str]]:
    return {run.id: [run_set.id for run_set in run.manifest.sets] for run in runs}


def named_or_shared(root: Path, args: argparse.Namespace, covered: Mapping[str, Sequence[str]]) -> store.Selection:
    """The sets `args` names, or else the ones every run covers, when they all cover the same ones.

    Raises:
        UsageError: runs that cover different sets and no set named.
        store.StoreError, FormatError: as `store.select` raises them.
    """
    if args.sets or args.suite:
        return store.select(root, sets=args.sets, suite=args.suite)
    if len({tuple(sorted(ids)) for ids in covered.values()}) > 1:
        each = "; ".join(f"run {run_id} {', '.join(ids)}" for run_id, ids in covered.items())
        raise UsageError(f"the runs cover different sets ({each}): name the sets to read with --set or --suite")
    return store.select(root, sets=next(iter(covered.values())))


def policy_of(reading: store.SetReading) -> policy.Policy:
    """The policy of a set with no problems. Raises ValueError for a set whose `set.toml` did not parse: its selection
    lists that as a problem, and a selection with problems is never scored."""
    if reading.info is None:
        raise ValueError(f"set {reading.id}: set.toml is unreadable")
    return reading.info.policy


def end(command: str, ended: Ended) -> int:
    if ended.lines:
        print("\n".join(ended.lines))
    log.error("%s: %s", command, ended)
    return ended.code


def refuse(found: Sequence[tuple[str, Problem]], summary: str) -> int:
    print("\n".join(problem_lines(found)))
    log.error("%s", summary)
    return Exit.FOUND


def problem_lines(found: Sequence[tuple[str, Problem]]) -> list[str]:
    return [f"{at}: {problem}" for at, problem in found]


def print_report(args: argparse.Namespace, rendered: list[str] | report.Json) -> None:
    print(json.dumps(rendered, indent=2, ensure_ascii=False) if args.json else "\n".join(rendered))
