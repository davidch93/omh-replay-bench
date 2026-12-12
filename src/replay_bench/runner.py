"""One run of an arm over its items: each item checked out, briefed, run by its role on the host and recorded, at most
`jobs` at once.

Three things stop a run. Its budget stops new items once the spend at list price reaches it, and lets the running ones
finish, since their spend is made. The cap guard and a signal also stop the running ones, whose sessions are
interrupted on the host: past an allowance every further step is billed, and a signal means stop now. However it stops,
every item the run planned ends with a findings file, so a run that stopped says which items it still owes.

`bench run` reads the config, the arm, the host and the sets, checks what the host serves, and hands this module a
`Plan`. This module composes the adapters an item needs, and nothing else does it.
"""

import json
import logging
import signal
import threading
import time
from collections.abc import Callable, Generator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path, PurePath
from typing import TextIO

from replay_bench.adapters import checkout, ghstandin, host, opencode, proc, store
from replay_bench.domain import fieldpaths
from replay_bench.domain import run as rules
from replay_bench.domain.model import Arm, Findings, HostRecord, Item, JsonValue, Price
from replay_bench.domain.parse import FormatError, parse_event
from replay_bench.roles import RoleModule

log = logging.getLogger(__name__)

REDACTED = "<the host's credential key>"
KEY_LEAK = "the host's credential key"
"""Named in `leak_paths` when an event held the host's key, which the events file then holds only redacted."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Planned:
    """One item the run runs."""

    item: Item
    bare: Path
    """The set's bare clone of the item's repo."""
    checkout: Path
    files: store.ItemFiles
    recorded: str | None = None
    """The brief the item's field quest sent the role, for an arm briefed with it."""
    not_run: str | None = None
    """Why the item cannot run, where it cannot: it ends `not-run` with this as its detail, before it starts."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Plan:
    """What `run` runs, all of it read and checked by the caller."""

    run: str
    arm: Arm
    role: RoleModule
    """The arm's role: what briefs each item and reads its reply."""
    agent: str
    items: tuple[Planned, ...]
    """In order: the order items start in."""
    home: host.Home
    record: HostRecord
    url: str
    password: str
    env: Mapping[str, str]
    """The host's environment, which its CLI and an item's `uv sync` run in."""
    price: Price
    booked_zero: str | None
    """The served model's provider where it books every call at $0, so a step booked above $0 stops the run."""
    roots: tuple[PurePath, ...]
    temp_dirs: tuple[PurePath, ...]
    """This machine's temp directory, given and resolved, which an OpenCode worktree a brief names sits under."""
    refused: tuple[str, ...]
    """What no brief and no tool call may name."""
    credential_key: str | None
    """The host's API key, which no events file may hold."""
    spent_usd: float
    """What the run spent before this invocation, at list price: its kept items and every earlier attempt. The budget
    counts it."""
    pilot: int | None = None
    """Start only this many items."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Ran:
    """How one planned item ended, with a line saying why, and what the runner saw of it, which its findings file
    keeps beside the findings."""

    key: str
    findings: Findings
    detail: str
    diagnostics: Mapping[str, JsonValue] = field(default_factory=dict)


@dataclass(slots=True)
class _State:
    """What the workers share, under `lock`: what each item has spent so far, how many items started, and why the run
    stops."""

    plan: Plan
    lock: threading.Lock = field(default_factory=threading.Lock)
    spent: dict[str, float] = field(default_factory=dict)
    started: int = 0
    halted: str | None = None
    """Why no new item starts."""
    stopped: str | None = None
    """Why the running items stop too."""

    def admit(self) -> str | None:
        """Start an item, or say why none starts."""
        with self.lock:
            budget = self.plan.arm.limits.budget_usd
            if self.halted is None and self.plan.spent_usd + sum(self.spent.values()) >= budget:
                self.halted = f"the budget of ${budget:g} is spent"
            if self.halted is None and self.plan.pilot is not None and self.started >= self.plan.pilot:
                return f"after the pilot's {self.plan.pilot} items"
            if self.halted is not None:
                return self.halted
            self.started += 1
            return None

    def spend(self, key: str, usd: float) -> None:
        with self.lock:
            self.spent[key] = usd

    def stop(self, reason: str) -> None:
        with self.lock:
            self.stopped = self.stopped or reason
            self.halted = self.halted or reason

    def stopping(self) -> bool:
        return self.stopped is not None


def run(plan: Plan, on_item: Callable[[Ran], None]) -> tuple[list[Ran], str | None]:
    """Run every item of `plan`, calling `on_item` as each one ends, and return them all in the plan's order, with why
    the run stopped short where it did. Every item ends with its findings file written. SIGINT and SIGTERM stop the run
    as the cap guard does."""
    state = _State(plan)
    reported = threading.Lock()

    def item(planned: Planned) -> Ran:
        ran = _item(state, planned)
        _write(planned, ran)
        with reported:
            on_item(ran)
        return ran

    with _signals(state), ThreadPoolExecutor(max_workers=plan.arm.limits.jobs) as pool:
        futures = [pool.submit(item, planned) for planned in plan.items]
        ran = [future.result() for future in futures]
    return ran, state.halted


@contextmanager
def _signals(state: _State) -> Generator[None]:
    """SIGINT and SIGTERM stop the run while it runs, from the main thread, the only one a handler can be set from."""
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


def _item(state: _State, planned: Planned) -> Ran:
    """Run one item, turning any failure into its outcome: a failure on one item never stops the others."""
    key = planned.item.key
    if planned.not_run is not None:
        return Ran(key=key, findings=Findings(outcome="not-run", findings=None), detail=planned.not_run)
    if (refusal := state.admit()) is not None:
        return Ran(key=key, findings=Findings(outcome="not-run", findings=None), detail=refusal)
    try:
        return _attempt(state, planned)
    except (checkout.CheckoutError, state.plan.role.BriefError, proc.ProcError, OSError) as error:
        return _infra(key, str(error))  # before the role ran, so nothing was spent
    except Exception as error:  # a bug in this tool: the item records it, and the others run on
        log.exception("%s: failed", key)
        return _infra(key, f"failed in this tool: {error!r}")


def _attempt(state: _State, planned: Planned) -> Ran:
    plan, item = state.plan, planned.item
    made = checkout.make(planned.bare, item, planned.checkout, sync_env=plan.env)
    ghstandin.write_issues(made.path / ".git", item.issues)
    brief = plan.role.render(
        item,
        plan.arm.brief,
        made.path,
        synced=made.synced,
        roots=plan.roots,
        temp_dirs=plan.temp_dirs,
        refused=plan.refused,
        recorded=planned.recorded,
    )
    planned.files.prompt.write_text(brief, encoding="utf-8")
    if state.stopping():
        return Ran(key=item.key, findings=Findings(outcome="aborted", findings=None), detail="stopped before it ran")
    stream = _Stream(state, item.key, planned.files.events, fieldpaths.tree(item, plan.roots, plan.temp_dirs))
    started = time.monotonic()
    streamed: proc.Streamed | None = None
    unreadable: str | None = None  # why the stream broke off, where it did
    try:
        with planned.files.events.open("w", encoding="utf-8") as events:
            stream.events = events
            streamed = opencode.run(
                plan.home.binary,
                url=plan.url,
                password=plan.password,
                agent=plan.agent,
                title=f"{plan.run}/{item.key}",
                brief=brief,
                cwd=made.path,
                env=plan.env,
                timeout_s=plan.arm.limits.timeout_s,
                on_line=stream.line,
                stopped=state.stopping,
            )
    except FormatError as error:
        unreadable = f"the host streamed an event this tool does not read: {error}"
    except OSError as error:
        unreadable = f"its events could not be kept: {error}"
    finally:
        if streamed is None or streamed.ending != "exited":
            _interrupt(plan, stream.tally.session, made.path)
    seconds = time.monotonic() - started
    if streamed is None:
        # The stream broke off: the item spent what its steps took, and its reply cannot be trusted.
        findings = rules.item_findings("infra", stream.leaks(), None, plan.price, seconds)
        return Ran(key=item.key, findings=findings, detail=unreadable or "its stream broke off")
    return _ended(state, item.key, stream, streamed, seconds)


@dataclass(slots=True)
class _Stream:
    """One item's events as they come: written to its events file with the host's key redacted, and tallied."""

    state: _State
    key: str
    path: Path
    tree: fieldpaths.Tree
    """The item's field tree, which no tool call may reach."""
    events: TextIO | None = None
    tally: rules.Tally = field(default_factory=rules.Tally)
    key_leaked: bool = False

    def leaks(self) -> rules.Tally:
        """The tally, with the host's key named among its leaks where an event held it."""
        return replace(self.tally, leaks=(*self.tally.leaks, KEY_LEAK)) if self.key_leaked else self.tally

    def line(self, line: str) -> None:
        plan = self.state.plan
        if plan.credential_key and plan.credential_key in line:
            line, self.key_leaked = line.replace(plan.credential_key, REDACTED), True
        if self.events is not None:
            self.events.write(line + "\n")
            self.events.flush()
        if not line.lstrip().startswith("{"):
            return  # the CLI's own notices, which are not events
        try:
            event = parse_event(json.loads(line), self.path)
        except json.JSONDecodeError as error:
            raise FormatError(self.path, "", f"an event that is not JSON: {error}") from error
        self.tally = rules.tally(self.tally, event, plan.refused, self.tree)
        if event.step is not None:
            self.state.spend(self.key, rules.list_cost(self.tally.usage, plan.price))
            if plan.booked_zero is not None and event.step.booked_usd > 0:
                self.state.stop(
                    f"the cap guard: a step was booked ${event.step.booked_usd:g} on {plan.booked_zero}, which books "
                    "$0 until its allowance is spent"
                )


def _ended(state: _State, key: str, stream: _Stream, streamed: proc.Streamed, seconds: float) -> Ran:
    plan, tally = state.plan, stream.leaks()
    exited = streamed.ending == "exited"
    findings = plan.role.parse(tally.reply) if exited else None
    outcome = rules.outcome_of(streamed.ending, streamed.returncode, tally, findings)
    ruling = plan.role.ruling(tally.reply) if exited else None
    record = rules.item_findings(outcome, tally, findings, plan.price, seconds, ruling=ruling)
    match outcome:
        case "ok":
            detail = f"{len(record.findings or ())} findings" + (f", ruled {record.ruling}" if record.ruling else "")
        case "unparsed":
            detail = "its reply holds no JSON in its role's shape"
        case "contaminated":
            detail = f"its role reached its own field repo, at {tally.reached}"
        case "timeout":
            detail = f"ran past {plan.arm.limits.timeout_s:g}s"
        case "aborted":
            detail = state.stopped or "stopped"
        case _:
            detail = "; ".join(tally.errors) or f"exited {streamed.returncode}: {streamed.stderr.strip()[-300:]}"
    diagnostics: dict[str, JsonValue] = {
        "session": tally.session,
        "ending": streamed.ending,
        "exit": streamed.returncode,
        "errors": list(tally.errors),
        "stderr": streamed.stderr,
    }
    return Ran(key=key, findings=record, detail=detail, diagnostics=diagnostics)


def _infra(key: str, detail: str) -> Ran:
    return Ran(key=key, findings=Findings(outcome="infra", findings=None), detail=detail)


def _interrupt(plan: Plan, session: str | None, directory: Path) -> None:
    """Stop the item's session on the host: its client is gone, and the server would run the session on. A stream
    that named no session, or an empty one, as a client that could not reach the server does, has none to stop."""
    if not session:
        return
    try:
        host.interrupt(plan.home, plan.record, session, directory)
    except host.HostError as error:
        log.error("session %s may still be running on host %s: %s", session, plan.home.name, error)


def _write(planned: Planned, ran: Ran) -> None:
    ended: dict[str, JsonValue] = {"detail": ran.detail, "ended": datetime.now(UTC).isoformat(timespec="seconds")}
    store.write_findings(planned.files.findings, ran.findings, {**ran.diagnostics, **ended})
