"""The `bench` command, and the composition root: the one package that wires config and adapters together. `main` and
`bench guard` live here, and every other command in a module of its own.

Exit codes: 0 ok, 1 a check found problems, 2 usage error, 3 refused for safety. Reports go to stdout; diagnostics go
to stderr through `logging`.
"""

import argparse
import logging
from collections.abc import Callable, Sequence
from pathlib import Path

from replay_bench import config, guard
from replay_bench.cli import host, match, run, runs, score, sets
from replay_bench.cli.common import Exit

log = logging.getLogger(__name__)

type Handler = Callable[[argparse.Namespace], int]


def main(argv: Sequence[str] | None = None) -> int:
    """Parse `argv` (default: the process's arguments), run the chosen command and return its exit code."""
    # A no-op when the root logger already has a handler, so a test harness's own capture stays in place.
    logging.basicConfig(format="bench: %(levelname)s: %(message)s")
    args = build_parser().parse_args(argv)
    handler: Handler = args.handler
    return handler(args)


def build_parser() -> argparse.ArgumentParser:
    """The whole subcommand tree."""
    parser = argparse.ArgumentParser(
        prog="bench",
        description="Replay OMH's judging roles on frozen field inputs and score them against the maintainer's fixes.",
    )
    commands = parser.add_subparsers(title="commands", metavar="<command>", required=True)

    host.add(commands)
    sets.add(commands)
    runs.add(commands)
    run.add(commands)
    match.add(commands)
    score.add(commands)

    check = commands.add_parser(
        "guard",
        help="refuse files that carry field content",
        description="Exit 1 if any file names a home path, the corpora directory or a [guard] pattern from the config. "
        "Exit 3, checking nothing, while the config is missing.",
    )
    check.add_argument(
        "--commit-msg",
        action="store_true",
        help="read each path as a git commit message file, which ends at git's scissors line",
    )
    check.add_argument("paths", nargs="+", type=Path, metavar="path", help="a file to check")
    check.set_defaults(handler=_guard)
    return parser


def _guard(args: argparse.Namespace) -> int:
    path = config.config_path()
    try:
        loaded = config.load(path)
    except config.ConfigError as error:
        log.error("%s", error)
        return Exit.USAGE
    if loaded is None:
        # Refused, not degraded to the built-in rules: pre-commit shows a passing hook's warnings to nobody, and the
        # internal names are listed only in the config, so a commit from a shell that misses it would pass them.
        log.error(
            "no config at %s: the guard passes nothing without your [guard] patterns. Copy config.example.toml there "
            "and list your internal names; 'patterns = []' declares that you have none",
            path,
        )
        return Exit.REFUSED
    rules = guard.BUILTIN_RULES + guard.config_rules(loaded.guard_patterns)
    scan = guard.scan_commit_message if args.commit_msg else guard.scan_file

    hits: list[guard.Hit] = []
    for file in args.paths:
        try:
            hits.extend(scan(file, rules))
        except OSError as error:
            log.error("%s: cannot read: %s", file, error.strerror or error)
            return Exit.USAGE
    if hits:
        print("\n".join(map(str, hits)), flush=True)
        log.error("field content: remove it, or end the line with '# field-guard: allow <reason>'")
        return Exit.FOUND
    return Exit.OK
