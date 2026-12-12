"""A round's owed verdicts graded by headless Claude Code: one session per matcher and bundle, at most `jobs` at once,
each reading its item's checkout.

The contract is the bundle in and the verdict out, in `schema/verdict.v1.json`'s shape, under `prompts/matcher.md`.
A session's verdict is kept only when it parses and passes `checks.check_verdict` against its bundle. Every session,
kept or not, adds a line to its matcher's attempts on the item, with what it cost, so a refused verdict is never lost
and its bundle stays owed for the next `bench match grade`.

The budget is soft, as a run's is: no new session starts once the spend reaches it, the running ones finish, and each
is told the most it may spend through `--max-budget-usd`. SIGINT and SIGTERM stop the running sessions too.

`bench match grade` reads the round, decides what is owed and builds the `Plan`. This module makes the checkouts the
plan names and runs the sessions, and nothing else composes those adapters.
"""

import contextlib
import hashlib
import logging
import signal
import threading
import time
from collections.abc import Callable, Generator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path

from replay_bench.adapters import checkout, claude, proc, store
from replay_bench.domain.checks import check_verdict
from replay_bench.domain.model import Attempt, Bundle, Item, Verdict
from replay_bench.domain.parse import FormatError, parse_verdict

log = logging.getLogger(__name__)

PROMPT: Traversable = resources.files("replay_bench").joinpath("prompts", "matcher.md")
SCHEMA: Traversable = resources.files("replay_bench").joinpath("schema", "verdict.v1.json")
DETAIL_CHARS = 300
"""How much of a session's error text an attempt keeps: the end, where the cause is."""


@dataclass(frozen=True, slots=True)
class Contract:
    """The matcher prompt and the verdict schema, as this checkout of the tool holds them."""

    prompt: str
    schema: str

    @property
    def prompt_sha256(self) -> str:
        return hashlib.sha256(self.prompt.encode()).hexdigest()

    @property
    def schema_sha256(self) -> str:
        return hashlib.sha256(self.schema.encode()).hexdigest()


def contract() -> Contract:
    """Read the prompt and the schema. Raises `OSError`."""
    return Contract(prompt=PROMPT.read_text(encoding="utf-8"), schema=SCHEMA.read_text(encoding="utf-8"))


def message(bundle_text: str, checkout_path: Path) -> str:
    """What a session is sent: where its item's tree is, then the bundle as the round holds it."""
    return f"The item's tree is at {checkout_path}.\n\nThe bundle:\n{bundle_text}"


@dataclass(frozen=True, slots=True, kw_only=True)
class Owed:
    """One verdict a matcher owes: its bundle, the file the round holds it in, the checkout its session reads, and
    where its verdict and its sessions go."""

    matcher: str
    bundle: Bundle
    bundle_file: Path
    checkout: Path
    files: store.VerdictFiles


@dataclass(frozen=True, slots=True, kw_only=True)
class Plan:
    """What `grade` runs, all of it read and checked by the caller."""

    round: str
    model: str
    owed: tuple[Owed, ...]
    """In order: the order sessions start in."""
    contract: Contract
    cwd: Path
    """The fixed, empty directory every session runs in."""
    env: Mapping[str, str]
    budget_usd: float
    timeout_s: float
    jobs: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Graded:
    """How one owed verdict went: the session's attempt, or None where no session started, with why."""

    owed: Owed
    attempt: Attempt | None
    detail: str


def checkouts(items: Mapping[str, tuple[Path, Item]], root: Path) -> dict[str, Path]:
    """Each item's checkout under `root`, by key, from its bare clone: kept where it is current, made where it is not.
    `items` names each by key with its set: `<set>/<key>`.

    Raises:
        checkout.CheckoutError, proc.ProcError: a checkout could not be made.
    """
    made: dict[str, Path] = {}
    for name, (bare, item) in items.items():
        path = root / name
        if not checkout.current(path, item):
            checkout.make(bare, item, path, sync_env=None)
        made[item.key] = path
    return made


@dataclass(slots=True)
class _State:
    plan: Plan
    lock: threading.Lock = field(default_factory=threading.Lock)
    spent: float = 0.0
    halted: str | None = None
    stopped: str | None = None

    def admit(self) -> tuple[float | None, str | None]:
        """What a new session may spend, or why none starts."""
        with self.lock:
            budget = self.plan.budget_usd
            if self.halted is None and self.spent >= budget:
                self.halted = f"the budget of ${budget:g} is spent"
            if self.halted is not None:
                return None, self.halted
            return budget - self.spent, None

    def spend(self, usd: float) -> None:
        with self.lock:
            self.spent += usd

    def stop(self, reason: str) -> None:
        with self.lock:
            self.stopped = self.stopped or reason
            self.halted = self.halted or reason

    def stopping(self) -> bool:
        return self.stopped is not None


def grade(plan: Plan, on_graded: Callable[[Graded], None]) -> tuple[list[Graded], float, str | None]:
    """Run a session for every owed verdict of `plan`, calling `on_graded` as each one ends, and return them in the
    plan's order, with what they spent and why grading stopped short where it did."""
    state = _State(plan)
    reported = threading.Lock()

    def one(owed: Owed) -> Graded:
        graded = _owed(state, owed)
        with reported:
            on_graded(graded)
        return graded

    with _signals(state), ThreadPoolExecutor(max_workers=plan.jobs) as pool:
        futures = [pool.submit(one, owed) for owed in plan.owed]
        done = [future.result() for future in futures]
    return done, state.spent, state.halted


@contextlib.contextmanager
def _signals(state: _State) -> Generator[None]:
    """SIGINT and SIGTERM stop the sessions, from the main thread, the only one a handler can be set from."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def handle(signum: int, _frame: object) -> None:
        state.stop(f"stopped by {signal.Signals(signum).name}")

    previous = {signum: signal.signal(signum, handle) for signum in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _owed(state: _State, owed: Owed) -> Graded:
    """One owed verdict's session, its failure turned into its attempt: one bundle's failure never stops the others."""
    allowance, refusal = state.admit()
    if allowance is None:
        return Graded(owed=owed, attempt=None, detail=refusal or "not run")
    plan = state.plan
    started = time.monotonic()
    try:
        command = claude.argv(
            model=plan.model,
            prompt=plan.contract.prompt,
            schema=plan.contract.schema,
            checkout=owed.checkout,
            budget_usd=allowance,
        )
        text = message(owed.bundle_file.read_text(encoding="utf-8"), owed.checkout)
        ran = claude.session(
            command, message=text, cwd=plan.cwd, env=plan.env, timeout_s=plan.timeout_s, stopped=state.stopping
        )
    except (proc.ProcError, OSError) as error:
        attempt, verdict = Attempt(outcome="failed", detail=str(error), seconds=time.monotonic() - started), None
    else:
        attempt, verdict = judged(ran, owed.bundle, owed.files.verdict, time.monotonic() - started, plan.timeout_s)
    state.spend(attempt.cost_usd or 0.0)
    try:
        if verdict is not None:
            store.write_verdict(owed.files.verdict, verdict)
        store.append_attempt(owed.files.attempts, attempt)
    except OSError as error:
        log.error("%s %s: its session could not be recorded: %s", owed.matcher, owed.bundle.key, error)
        return Graded(owed=owed, attempt=None, detail=f"not recorded: {error}")
    return Graded(owed=owed, attempt=attempt, detail=attempt.detail)


def judged(
    ran: claude.Session, bundle: Bundle, where: Path, seconds: float, timeout_s: float
) -> tuple[Attempt, Verdict | None]:
    """The attempt one session makes on `bundle`, and its verdict where it is kept: it parses as a verdict and passes
    every check against the bundle. `where` names the verdict in a parse's refusal."""
    result = ran.result
    failed = Attempt(
        outcome="failed",
        detail="",
        seconds=seconds,
        cost_usd=result.cost_usd if result else None,
        turns=result.turns if result else None,
        session=result.session if result else None,
        models=result.models if result else (),
    )
    if ran.ending != "exited":
        return replace(failed, detail=f"ran past {timeout_s:g}s" if ran.ending == "timeout" else "stopped"), None
    if result is None:
        return replace(failed, detail=f"exited {ran.returncode}, and {ran.unreadable}: {_tail(ran.stderr)}"), None
    if result.is_error or result.subtype != "success" or ran.returncode != 0:
        return replace(failed, detail=f"{result.subtype}, exit {ran.returncode}: {_tail(result.text)}"), None
    if result.structured_output is None:
        return replace(failed, detail="it gave no structured output"), None
    try:
        verdict = parse_verdict(result.structured_output, where)
    except FormatError as error:
        problems = [f"{error.field}: {error.reason}" if error.field else error.reason]
    else:
        if not (found := check_verdict(bundle, verdict)):
            return replace(failed, outcome="accepted", detail=f"graded {len(verdict.sides)} sides"), verdict
        problems = [str(problem) for problem in found]
    count = f"{len(problems)} {'problem' if len(problems) == 1 else 'problems'}"
    rejected = replace(
        failed,
        outcome="rejected",
        detail=f"its verdict has {count}",
        problems=tuple(problems),
        output=result.structured_output,
    )
    return rejected, None


def _tail(text: str) -> str:
    return text.strip()[-DETAIL_CHARS:] or "(nothing)"
