"""What one item of a run comes to, read from its role's event stream: the tally of its steps, its cost at list price
and its outcome; and the facts a run rests on, which a resumed run must still rest on, and so must the runs a compare
pools on one side."""

import statistics
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Literal

from replay_bench.domain.checks import Problem
from replay_bench.domain.fieldpaths import Tree, named, reached
from replay_bench.domain.model import (
    ROLE_AGENTS,
    Arm,
    Event,
    Finding,
    Findings,
    HostBundle,
    HostRecord,
    OmhRelease,
    Outcome,
    Price,
    Ruling,
    RunFacts,
    RunManifest,
    ServedAgent,
    Usage,
)
from replay_bench.domain.parse import SHA256

type Ending = Literal["exited", "timeout", "stopped"]
"""How the role's process ended: by itself, killed at the item's wall clock, or stopped by the run."""

MTOK = 1_000_000


@dataclass(frozen=True, slots=True, kw_only=True)
class Tally:
    """One item's event stream so far."""

    session: str | None = None
    """The session the host runs the item in: the one to interrupt when the run stops."""
    steps: int = 0
    usage: Usage = field(default_factory=Usage)
    reply: str = ""
    """The last text part: the role's reply once the stream ends."""
    errors: tuple[str, ...] = ()
    leaks: tuple[str, ...] = ()
    """The searched names any tool call's input, output or error held, each once, in the order first seen."""
    reached: str | None = None
    """The first path of the item's own field tree a tool call reached, as `fieldpaths.reached` reads one."""


def tally(so_far: Tally, event: Event, searched: Sequence[str], tree: Tree) -> Tally:
    """`so_far` with `event` counted in. `searched` is what a tool call must not name, and `tree` the item's field tree,
    which it must not reach."""
    session = so_far.session or event.session
    if event.step is not None:
        return replace(so_far, session=session, steps=so_far.steps + 1, usage=so_far.usage + event.step)
    if event.text is not None:
        return replace(so_far, session=session, reply=event.text)
    if event.error is not None:
        return replace(so_far, session=session, errors=(*so_far.errors, event.error))
    if (call := event.tool) is not None:
        leaks = tuple(dict.fromkeys((*so_far.leaks, *named(f"{call.input}\n{call.output}", searched))))
        return replace(so_far, session=session, leaks=leaks, reached=so_far.reached or reached(tree, call))
    return replace(so_far, session=session)


def list_cost(usage: Usage, price: Price) -> float:
    """What `usage` costs at `price`, in dollars, with reasoning tokens priced as output."""
    return (
        usage.input * price.input
        + (usage.output + usage.reasoning) * price.output
        + usage.cache_read * price.cache_read
        + usage.cache_write * price.cache_write
    ) / MTOK


def priced_as(model: str) -> str:
    """The `[prices]` key of a served model: its `provider/model`, without the `#variant`, which moves no price."""
    return model.split("#", 1)[0]


def provider_of(model: str) -> str:
    return model.split("/", 1)[0]


def outcome_of(ending: Ending, returncode: int | None, so_far: Tally, findings: tuple[Finding, ...] | None) -> Outcome:
    """How an item whose role ran ended. A stopped or timed-out run is that, whatever it replied; a run that exited
    non-zero or streamed an error is `infra`, since its reply cannot be trusted whole; a role that reached its item's
    own field tree is `contaminated`, since it may have read the fix; otherwise the reply is scored, parsed or raw."""
    if ending == "stopped":
        return "aborted"
    if ending == "timeout":
        return "timeout"
    if returncode != 0 or so_far.errors:
        return "infra"
    if so_far.reached is not None:
        return "contaminated"
    return "ok" if findings is not None else "unparsed"


def item_findings(
    outcome: Outcome,
    so_far: Tally,
    findings: tuple[Finding, ...] | None,
    price: Price,
    seconds: float,
    *,
    ruling: Ruling | None = None,
) -> Findings:
    """The record of an item whose role ran: its findings and its ruling where it ended `ok`, and what its stream
    took."""
    usage = so_far.usage
    return Findings(
        outcome=outcome,
        findings=findings if outcome == "ok" else None,
        ruling=ruling if outcome == "ok" else None,
        raw=so_far.reply,
        cost_usd=usage.booked_usd,
        list_cost_usd=list_cost(usage, price),
        tokens_in=usage.input + usage.cache_read + usage.cache_write,
        tokens_out=usage.output + usage.reasoning,
        steps=so_far.steps,
        seconds=seconds,
        leak_paths=so_far.leaks,
    )


def run_facts(
    arm: Arm,
    *,
    arm_path: str,
    arm_sha256: str,
    host: str,
    record: HostRecord,
    served: ServedAgent,
    opencode: str,
    tool_commit: str | None,
    started: date,
) -> RunFacts:
    """The facts a run of `arm` on host `host` rests on, from its record and what it serves: the agent `served` and
    the CLI version `opencode`."""
    return RunFacts(
        arm=arm_path,
        arm_sha256=arm_sha256,
        role=arm.role,
        brief=arm.brief,
        host=host,
        opencode=opencode,
        omh=record.omh,
        config_sha256=record.config_sha256,
        agent=ROLE_AGENTS[arm.role],
        model=served.model,
        system_sha256=served.system_sha256,
        tool_commit=tool_commit,
        started=started,
    )


RESUMED_FACTS: tuple[tuple[str, str], ...] = (
    ("role", "role"),
    ("brief", "brief shape"),
    ("opencode", "OpenCode"),
    ("omh", "OMH"),
    ("config_sha256", "host config"),
    ("agent", "agent"),
    ("model", "model"),
    ("system_sha256", "system prompt"),
)
"""The facts a resumed run must share with its manifest, beside the step bound, and a run pooled on one side of a
compare with the side's first. The arm file is not one of them: a run stopped by its budget resumes under a raised
one."""


def resume_problems(
    facts: RunFacts, recorded_bound: int | None, now: RunFacts, step_bound: int | None, *, run: str
) -> list[Problem]:
    """Each fact a resume of run `run`, recorded as `facts` and `recorded_bound`, would change: one run never mixes two
    configurations."""
    return [
        Problem(rule="facts-differ", where=f"run {run}", detail=f"{label}: ran {ran}, now {current}")
        for label, ran, current in _moved(facts, recorded_bound, now, step_bound)
    ]


def pooled_problems(runs: Sequence[tuple[str, RunManifest]]) -> list[Problem]:
    """Each fact on which a run of `runs`, by id, differs from the first run `bench run` ran among them: runs pooled on
    one side of a compare are one configuration, as a resumed run is. A run imported from a kit records no facts, and
    pools with any."""
    ran = [(run, manifest.made, manifest.step_bound) for run, manifest in runs if isinstance(manifest.made, RunFacts)]
    if not ran:
        return []
    (first, facts, bound), *others = ran
    return [
        Problem(rule="facts-differ", where=f"run {run}", detail=f"{label}: {own}, where run {first} ran {firsts}")
        for run, other, other_bound in others
        for label, firsts, own in _moved(facts, bound, other, other_bound)
    ]


def _moved(facts: RunFacts, bound: int | None, other: RunFacts, other_bound: int | None) -> list[tuple[str, str, str]]:
    """Each fact of `RESUMED_FACTS`, and the step bound, on which `other` differs from `facts`: its label, then each
    side's value as shown."""
    moved = [
        (label, _shown(value), _shown(other_value))
        for field, label in RESUMED_FACTS
        if (value := getattr(facts, field)) != (other_value := getattr(other, field))
    ]
    if bound != other_bound:
        moved.append(("step bound", str(bound), str(other_bound)))
    return moved


def _shown(value: object) -> str:
    match value:
        case None:
            return "none"
        case OmhRelease(version=version):
            return f"release {version}"
        case HostBundle(tree_hash=tree_hash):
            return f"bundle {tree_hash[:12]}"
        case str() if SHA256.fullmatch(value):
            return value[:12]
        case _:
            return str(value)


def projected_usd(costs: Sequence[float], items: int) -> float | None:
    """A full run's list cost, from the mean of `costs` over `items` items: what a pilot tells, and no more."""
    return statistics.fmean(costs) * items if costs else None
