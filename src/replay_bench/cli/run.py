"""`bench run`: check an arm, its host and its sets, and hand `runner.py` the plan it runs."""

import argparse
import hashlib
import logging
import shlex
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from replay_bench import config, runner
from replay_bench.adapters import credential, ghstandin, git, host, proc, store
from replay_bench.cli.common import (
    Commands,
    Ended,
    Exit,
    Found,
    UsageError,
    count,
    end,
    host_base,
    host_home,
    hosts_root_refusal,
    load_config,
    policy_of,
    problem_lines,
    served_check,
    tool_commit,
)
from replay_bench.domain import fieldpaths
from replay_bench.domain import host as host_rules
from replay_bench.domain import run as run_rules
from replay_bench.domain.checks import Problem
from replay_bench.domain.model import (
    OUTCOMES,
    SCORED_OUTCOMES,
    Arm,
    BriefShape,
    Findings,
    HostRecord,
    Item,
    JsonValue,
    KitImport,
    Price,
    Role,
    RunFacts,
    RunManifest,
    RunSet,
    ServedAgent,
)
from replay_bench.domain.parse import FormatError
from replay_bench.roles import RoleModule, oracle, reviewer

log = logging.getLogger(__name__)

ROLE_MODULES: Mapping[Role, RoleModule] = {"reviewer": reviewer, "oracle": oracle}
"""The module that briefs each role and reads its replies."""
NO_RECORDED_BRIEF = "no recorded brief: its field quests never dispatched the role"
"""Why an item of an arm briefed with recorded briefs ends `not-run` when it has none."""


def add(commands: Commands) -> None:
    run = commands.add_parser(
        "run",
        help="replay an arm over a set or a suite",
        description="Run the arm's role on each item of the sets on the arm's host, and record each item's outcome in "
        "runs/<run-id>/. Running a run again runs only its items that did not end ok or unparsed, or whose role "
        "reached its own field repo, on a host that must serve what the run began on (exit 3 if not). No new item "
        "starts once the run's spend at list price reaches the arm's budget; the cap guard and SIGINT stop the running "
        "items too. Exit 1 while any item is owed.",
    )
    run.add_argument("arm", type=Path, help="the arm's TOML file")
    run.add_argument("run_id", metavar="run-id", help="the run's name; an existing run is resumed")
    run.add_argument("--host", help="the host to run on; default: the arm's name")
    sets = run.add_mutually_exclusive_group()
    sets.add_argument(
        "--set", action="append", default=[], dest="sets", metavar="set", help="a set to run; repeat for several"
    )
    sets.add_argument("--suite", metavar="suite", help="run every set of this suite")
    run.add_argument(
        "--pilot", type=count, metavar="N", help="start only N items, then print the full run's projected cost"
    )
    run.add_argument("--force", action="store_true", help="run the items that ended ok or unparsed again too")
    run.set_defaults(handler=_run)


def _run(args: argparse.Namespace) -> int:
    if (loaded := load_config()) is None:
        return Exit.USAGE
    try:
        held = store.hold_run(loaded.data_root, args.run_id)
    except store.RunBusy as busy:
        log.error("run: %s", busy)
        return Exit.REFUSED
    except (store.StoreError, OSError) as error:
        log.error("run: %s", error)
        return Exit.USAGE
    with held:
        return _run_held(loaded, args)


def _run_held(loaded: config.Config, args: argparse.Namespace) -> int:
    """`bench run`, once this process holds the run: from what it checks to the run's end."""
    try:
        prepared = _prepare_run(loaded, args)
    except UsageError as error:
        log.error("run: %s", error)
        return Exit.USAGE
    except Ended as ended:
        return end("run", ended)
    return _execute_run(loaded, prepared)


@dataclass(frozen=True, slots=True, kw_only=True)
class _Prepared:
    """A run checked and ready to start: its plan, its manifest where it is new, and the run as it stood."""

    plan: runner.Plan
    manifest: RunManifest | None
    """None for a run being resumed, whose manifest stands."""
    keys: tuple[str, ...]
    """Every item the run covers, in order."""
    kept: Mapping[str, Findings]
    """The items it keeps from before: scored, and not forced to run again."""
    earlier: tuple[Findings, ...]
    """The run's other records from before, set aside or replaced as their items start: what they spent is the run's."""
    again: str
    """The command that runs the run again, as this one named its arm and host."""


def _prepare_run(loaded: config.Config, args: argparse.Namespace) -> _Prepared:
    """Everything `bench run` checks before it starts an item, in the order a refusal costs least.

    Raises:
        UsageError: an argument or the config names nothing a run can use.
        Ended: the run would break a rule (exit 3), or a set, a brief or a findings file has problems (exit 1).
    """
    root = loaded.data_root
    if not loaded.field_roots:
        raise UsageError("the config names no [fields] roots: a brief's field paths would reach the role unrewritten")
    if refusal := hosts_root_refusal(loaded):
        raise Ended(Exit.REFUSED, f"{refusal}: set [roots] hosts elsewhere")
    try:
        arm = config.load_arm(args.arm)
        arm_sha256 = hashlib.sha256(args.arm.read_bytes()).hexdigest()
        name = args.host or arm.name
        home = host_home(loaded, name)
        record = host.read(home)
        base, _ = host_base(loaded.host, arm)
        existing = _existing_run(root, args.run_id)
        attempts = store.attempts_of(root, args.run_id) if existing is not None else []
    except (config.ConfigError, FormatError, store.StoreError, OSError) as error:
        raise UsageError(str(error)) from error
    selection = _run_selection(root, args, existing)
    recorded = _recorded_briefs(root, arm, selection)
    agent, opencode = _served_agent(loaded, arm, home, record, base)
    facts = run_rules.run_facts(
        arm,
        arm_path=str(args.arm.absolute()),
        arm_sha256=arm_sha256,
        host=name,
        record=record,
        served=agent,
        opencode=opencode,
        tool_commit=tool_commit("run"),
        started=date.today(),
    )
    if existing is not None:
        _check_resume(existing, facts, agent.steps)
    price, booked_zero = _price(loaded, agent)
    kept = {} if existing is None or args.force else _kept(loaded, existing, selection)
    earlier = (
        () if existing is None else (*(found for key, found in existing.findings.items() if key not in kept), *attempts)
    )
    refused = fieldpaths.needles(loaded.field_roots, root, config.CORPORA)
    briefs = _Briefs(
        role=ROLE_MODULES[arm.role],
        shape=arm.brief,
        roots=loaded.field_roots,
        temp_dirs=loaded.temp_dirs,
        refused=refused,
        recorded=recorded,
    )
    if existing is not None:
        _check_kept_briefs(loaded, briefs, selection, existing, kept)
    items = _planned(selection, kept, home, root, args.run_id, briefs)
    _check_briefs(briefs, items)
    url, password, credential_key = _host_access(home, record)
    plan = runner.Plan(
        run=args.run_id,
        arm=arm,
        role=briefs.role,
        agent=agent.id,
        items=items,
        home=home,
        record=record,
        url=url,
        password=password,
        env=home.env(loaded.host.env),
        price=price,
        booked_zero=booked_zero,
        roots=loaded.field_roots,
        temp_dirs=loaded.temp_dirs,
        refused=refused,
        credential_key=credential_key,
        spent_usd=_list_cost((*kept.values(), *earlier)),
        pilot=args.pilot,
    )
    run_sets = tuple(
        RunSet(id=reading.id, content_hash=store.content_hash(reading.path, policy_of(reading)))
        for reading in selection.readings
    )
    manifest = None if existing is not None else RunManifest(sets=run_sets, made=facts, step_bound=agent.steps)
    keys = tuple(entry.key for reading in selection.readings for entry in reading.entries)
    again = shlex.join(["bench", "run", str(args.arm), args.run_id, *(["--host", args.host] if args.host else [])])
    return _Prepared(plan=plan, manifest=manifest, keys=keys, kept=kept, earlier=earlier, again=again)


@dataclass(frozen=True, slots=True, kw_only=True)
class _Briefs:
    """How the run briefs its items: by its role, in its arm's shape, with field paths rewritten from `roots` and
    `temp_dirs`, and none of `refused` named."""

    role: RoleModule
    shape: BriefShape
    roots: Sequence[Path]
    temp_dirs: Sequence[Path]
    refused: Sequence[str]
    recorded: Mapping[str, str | None] | None
    """Each item's recorded brief, None for one with none, for an arm briefed with them; None for any other arm."""

    def recorded_of(self, key: str) -> str | None:
        return None if self.recorded is None else self.recorded[key]

    def not_run(self, key: str) -> str | None:
        """Why item `key` cannot run: it has no recorded brief, for an arm briefed with them."""
        return NO_RECORDED_BRIEF if self.recorded is not None and self.recorded[key] is None else None

    def render(self, item: Item, checkout: Path, *, synced: bool) -> str:
        """`item`'s brief at `checkout`. Raises the role's `BriefError`."""
        return self.role.render(
            item,
            self.shape,
            checkout,
            synced=synced,
            roots=self.roots,
            temp_dirs=self.temp_dirs,
            refused=self.refused,
            recorded=self.recorded_of(item.key),
        )


def _recorded_briefs(root: Path, arm: Arm, selection: store.Selection) -> dict[str, str | None] | None:
    """Each item's recorded brief, by key, for an arm briefed with them: None for an item none of whose field quests
    dispatched the role. None for an arm briefed otherwise.

    Raises:
        Ended: a set's recorded briefs were never imported or cannot be read, or say nothing of one of its items
            (exit 1).
    """
    if arm.brief != "recorded":
        return None
    recorded: dict[str, str | None] = {}
    problems: Found = []
    for reading in selection.readings:
        try:
            briefs = store.read_briefs(root, arm.role, reading.id)
        except store.StoreError as error:
            problems.append((reading.id, Problem(rule="briefs-missing", where=store.BRIEFS_FILE, detail=str(error))))
            continue
        except FormatError as error:
            problems.append((reading.id, Problem(rule="unreadable", where=store.BRIEFS_FILE, detail=str(error))))
            continue
        problems += [
            (reading.id, Problem(rule="brief-unrecorded", where=entry.key, detail="its set's briefs.json omits it"))
            for entry in reading.entries
            if entry.key not in briefs
        ]
        recorded |= briefs
    if problems:
        raise Ended(
            Exit.FOUND,
            "the recorded briefs do not cover every item: bench sets oracle-briefs imports a set's",
            problem_lines(problems),
        )
    return recorded


def _planned(
    selection: store.Selection,
    kept: Mapping[str, Findings],
    home: host.Home,
    root: Path,
    run_id: str,
    briefs: _Briefs,
) -> tuple[runner.Planned, ...]:
    """Every item of `selection` the run does not keep, in order, each checked out under the host's `work/`."""
    return tuple(
        runner.Planned(
            item=entry.item,
            bare=store.repo_path(reading.path, entry.item),
            checkout=home.path / "work" / run_id / entry.key,
            files=store.item_files(root, run_id, entry.key),
            recorded=briefs.recorded_of(entry.key),
            not_run=briefs.not_run(entry.key),
        )
        for reading in selection.readings
        for entry in reading.entries
        if entry.key not in kept
    )


def _host_access(home: host.Home, record: HostRecord) -> tuple[str, str, str | None]:
    """The host's server URL and password, and the API key its store holds, which no events file may keep.

    Raises:
        Ended: the host is not up, or its password or store cannot be read (exit 1).
    """
    if record.server is None or record.credential is None:
        raise Ended(Exit.FOUND, f"host {home.name} is not up: bench host down {home.name} --purge, then bench host up")
    try:
        password = home.password.read_text(encoding="utf-8").strip()
        key = credential.key_of(home.store, record.credential.id)
    except (OSError, credential.CredentialError) as error:
        raise Ended(Exit.FOUND, f"host {home.name}: {error}") from error
    return record.server.url, password, key or None


def _check_resume(existing: store.RunReading, facts: RunFacts, step_bound: int | None) -> None:
    """Raise `Ended` (exit 3), naming each fact, when a resume of `existing` would run on another configuration than it
    began on."""
    recorded = existing.manifest.made
    if isinstance(recorded, RunFacts) and (
        problems := run_rules.resume_problems(
            recorded, existing.manifest.step_bound, facts, step_bound, run=existing.id
        )
    ):
        lines = [str(problem) for problem in problems]
        raise Ended(Exit.REFUSED, f"run {existing.id} began on another configuration: run it under a new id", lines)


def _existing_run(root: Path, run_id: str) -> store.RunReading | None:
    """Run `run_id` as it stands, where it has a manifest; None for a new run.

    Raises:
        Ended: a round grades or blinds the run, or it was imported: neither is ever written again (exit 3). Or a
            findings file of it does not parse (exit 1): what that attempt spent and how it ended are unknown, so the
            run cannot count its budget or say what it owes.
        store.StoreError, FormatError: as `store.read_run` raises them, but for a run that is not there; FormatError
            too for a round whose manifest is unreadable.
    """
    if graded := store.rounds_naming(root, run_id):
        raise Ended(
            Exit.REFUSED,
            f"round {', '.join(graded)} grades run {run_id}, so its findings never change: run it under a new id",
        )
    if not (store.run_path(root, run_id) / store.MANIFEST_FILE).is_file():
        return None
    existing = store.read_run(root, run_id)
    if isinstance(existing.manifest.made, KitImport):
        raise Ended(Exit.REFUSED, f"run {run_id} was imported from a kit: run the arm under a new id")
    if existing.problems:
        lines = [str(problem) for problem in existing.problems]
        raise Ended(
            Exit.FOUND, f"run {run_id} holds findings files that do not parse: fix each, then run it again", lines
        )
    return existing


def _run_selection(root: Path, args: argparse.Namespace, existing: store.RunReading | None) -> store.Selection:
    """The sets the run covers: those named for a new run, and those its manifest names for one being resumed.

    Raises:
        UsageError: a new run names no set, or a resumed one names others than it covers.
        Ended: a set has problems (exit 1).
    """
    named = list(args.sets) if args.sets else None
    try:
        if existing is not None:
            covered = [run_set.id for run_set in existing.manifest.sets]
            if args.suite is not None:
                named = list(store.read_suite(root, args.suite).sets)
            if named is not None and named != covered:
                raise UsageError(f"run {existing.id} covers {', '.join(covered)}: name those sets, or none")
            selection = store.select(root, sets=covered)
        elif named is None and args.suite is None:
            raise UsageError("name the sets a new run covers, with --set or --suite")
        else:
            selection = store.select(root, sets=named or (), suite=args.suite)
    except (store.StoreError, FormatError) as error:
        raise UsageError(str(error)) from error
    if selection.problems:
        names = ", ".join(reading.id for reading in selection.readings)
        lines = problem_lines(selection.problems)
        raise Ended(Exit.FOUND, f"{names}: problems in the answer key: bench sets check {names}", lines)
    return selection


def _served_agent(
    loaded: config.Config, arm: Arm, home: host.Home, record: HostRecord, base: Mapping[str, JsonValue]
) -> tuple[ServedAgent, str]:
    """The role's agent as the host serves it, and the version its CLI reports, once the host is checked against the
    arm as `bench host check` checks it.

    Raises:
        Ended: the host is not up (exit 1), or it serves other than the arm (exit 3).
    """
    try:
        served, problems = served_check(loaded.host, arm, home, record, base)
    except (host.HostError, proc.ProcError) as error:
        raise Ended(Exit.FOUND, str(error)) from error
    if problems:
        lines = [str(problem) for problem in problems]
        raise Ended(
            Exit.REFUSED, f"host {home.name} does not serve arm {arm.name}: bench host check {home.name}", lines
        )
    agent = next(agent for agent in served.agents if agent.id == host_rules.agent_of(arm))
    return agent, served.opencode


def _price(loaded: config.Config, agent: ServedAgent) -> tuple[Price, str | None]:
    """The list price of the model the agent is served with, and its provider where that books every call at $0.

    Raises:
        UsageError: the agent is served no model, or the config names no price for it: a run's budget is reckoned in
            list prices, so a run with none would have no budget.
    """
    if agent.model is None:
        raise UsageError(f"the host serves agent {agent.id} no model, so the run has no price to budget in")
    priced_as = run_rules.priced_as(agent.model)
    if (price := loaded.prices.get(priced_as)) is None:
        raise UsageError(f"the config names no list price for {priced_as}: add it under [prices]")
    provider = run_rules.provider_of(agent.model)
    return price, provider if provider in loaded.booked_zero else None


def _list_cost(records: Sequence[Findings]) -> float:
    return sum(found.list_cost_usd or 0.0 for found in records)


def _kept(loaded: config.Config, existing: store.RunReading, selection: store.Selection) -> dict[str, Findings]:
    """The items a resumed run keeps: those that ended scored, but for one whose role reached its own field repo by the
    tool calls its events file records, read again on every resume. An item recorded before this tool read the reach
    ended scored with it, and is owed as one that ended `contaminated` is.

    Raises:
        Ended: the events file of an item that ended scored cannot be read (exit 1).
    """
    scored = {key: found for key, found in existing.findings.items() if found.outcome in SCORED_OUTCOMES}
    items = [entry.item for reading in selection.readings for entry in reading.entries if entry.key in scored]
    reached = _reached(loaded, existing.id, items)
    for key, path in reached.items():
        log.warning(
            "%s: ended %s, but its role reached its own field repo, at %s: it runs again",
            key,
            scored[key].outcome,
            path,
        )
    return {key: found for key, found in scored.items() if key not in reached}


def _reached(loaded: config.Config, run_id: str, items: Sequence[Item]) -> dict[str, str]:
    """For each of `items` whose role reached its own field tree, by the tool calls run `run_id` recorded of it, the
    first path it reached.

    Raises:
        Ended: an item's events file cannot be read (exit 1).
    """
    reached: dict[str, str] = {}
    problems: list[Problem] = []
    for item in items:
        events = store.item_files(loaded.data_root, run_id, item.key).events
        tree = fieldpaths.tree(item, loaded.field_roots, loaded.temp_dirs)
        try:
            calls = [event.tool for event in store.read_events(events) if event.tool is not None]
        except FormatError as error:
            problems.append(Problem(rule="unreadable", where=events.name, detail=error.reason))
            continue
        if path := next(filter(None, (fieldpaths.reached(tree, call) for call in calls)), None):
            reached[item.key] = path
    if problems:
        lines = [str(problem) for problem in problems]
        raise Ended(
            Exit.FOUND, f"run {run_id} holds events files that cannot be read: fix each, then run it again", lines
        )
    return reached


def _check_kept_briefs(
    loaded: config.Config,
    briefs: _Briefs,
    selection: store.Selection,
    existing: store.RunReading,
    kept: Mapping[str, Findings],
) -> None:
    """Raise `Ended` (exit 3) when an item a resume keeps ran with another brief than this tool renders for it now.
    The brief is the role's input beside what the host serves, so one run never mixes two: a change to this tool's
    brief shapes, or to an item's text in its set, would otherwise go unseen. Each item is rendered at the checkout the
    run gave it, on the host the run began on."""
    recorded = existing.manifest.made
    assert isinstance(recorded, RunFacts)  # `_existing_run` refuses an imported run
    work = host_home(loaded, recorded.host).path / "work" / existing.id
    problems = [
        Problem(
            rule="brief-differs", where=entry.key, detail="its prompt.md is not its brief as this tool renders it now"
        )
        for reading in selection.readings
        for entry in reading.entries
        if entry.key in kept
        and not _briefed_as(
            briefs, entry.item, work / entry.key, store.item_files(loaded.data_root, existing.id, entry.key).prompt
        )
    ]
    if problems:
        raise Ended(
            Exit.REFUSED,
            f"run {existing.id} keeps items briefed otherwise than this tool briefs them now: run it under a new id",
            [str(problem) for problem in problems],
        )


def _briefed_as(briefs: _Briefs, item: Item, checkout: Path, prompt: Path) -> bool:
    """Whether `prompt` holds `item`'s brief as it renders now at `checkout`, synced or not: a tree's `uv.lock`, which
    `synced` stands for, is fixed by its commit. Both are compared as written, line endings included."""
    try:
        ran_with = prompt.read_text(encoding="utf-8", newline="")
        now = {briefs.render(item, checkout, synced=synced) for synced in (False, True)}
    except OSError, UnicodeDecodeError, briefs.role.BriefError:
        return False
    return ran_with in now


def _check_briefs(briefs: _Briefs, items: Sequence[runner.Planned]) -> None:
    """Render every item's brief before any item starts, so a brief that would name a field path, or a tree its replay
    checkout does not hold, stops the run before it spends anything: the role would find that tree missing and rule
    on nothing. Whether a checkout is synced adds a line that names no path. An item that cannot run has no brief to
    render.

    Raises:
        Ended: a brief cannot be rendered or served, or git cannot read an item's tree (exit 1).
    """
    problems: Found = []
    for planned in items:
        if planned.not_run is not None:
            continue
        key = planned.item.key
        try:
            brief = briefs.render(planned.item, planned.checkout, synced=False)
        except briefs.role.BriefError as error:
            problems.append((key, Problem(rule="brief-unrenderable", where=key, detail=str(error))))
            continue
        if (unserved := _unserved(planned, brief)) is not None:
            problems.append((key, unserved))
    if problems:
        raise Ended(Exit.FOUND, "the run cannot brief every item", problem_lines(problems))


def _unserved(planned: runner.Planned, brief: str) -> Problem | None:
    """The problem with `planned`'s `brief` where it names a tree its replay checkout does not hold, read off the tree
    at its reviewed head, which the checkout is made from. A bare clone without that commit is not read: the item's
    checkout fails when it starts, and the item ends `infra`.

    Raises:
        Ended: git cannot be started, or ran past its bound (exit 1).
    """
    item = planned.item
    try:
        tree = git.top_level(planned.bare, item.pre_review_head)
    except proc.ProcError as error:
        raise Ended(Exit.FOUND, f"{item.key}: git cannot read its tree: {error}") from error
    if tree is None or not (found := fieldpaths.unserved(brief, planned.checkout, tree)):
        return None
    detail = f"its brief would name {', '.join(found)}, which its replay checkout does not hold"
    return Problem(rule="brief-unserved", where=item.key, detail=detail)


def _execute_run(loaded: config.Config, prepared: _Prepared) -> int:
    """Start the run `prepared` plans, report each item as it ends and the run once it stops; exit 1 while it owes
    any item it did not mean to leave, 0 otherwise."""
    plan = prepared.plan
    try:
        ghstandin.install(plan.home.bin, Path(sys.executable))
        if prepared.manifest is not None:
            store.begin_run(loaded.data_root, plan.run, prepared.manifest)
        for planned in plan.items:
            store.set_aside(planned.files)
        run_dir = store.run_path(loaded.data_root, plan.run)
        run_log = (run_dir / store.RUN_LOG).open("a", encoding="utf-8")
    except (OSError, store.StoreError) as error:
        log.error("run: %s", error)
        return Exit.FOUND
    diagnostics = logging.FileHandler(run_dir / store.RUN_LOG, encoding="utf-8")
    logging.getLogger("replay_bench").addHandler(diagnostics)
    with run_log:

        def report(line: str) -> None:
            print(line, flush=True)
            run_log.write(line + "\n")
            run_log.flush()

        report(_run_heading(plan, prepared))
        try:
            ran, halted = runner.run(plan, lambda item: report(_ran_line(item)))
        finally:
            logging.getLogger("replay_bench").removeHandler(diagnostics)
            diagnostics.close()
        for line in _run_summary(plan, prepared, ran, halted):
            report(line)
    owed = halted is not None or any(
        item.findings.outcome not in SCORED_OUTCOMES and item.findings.outcome != "not-run" for item in ran
    )
    return Exit.FOUND if owed else Exit.OK


def _run_heading(plan: runner.Plan, prepared: _Prepared) -> str:
    cannot = _cannot_run(plan)
    kept = f", {len(prepared.kept)} kept from before" if prepared.kept else ""
    unbriefed = f", {cannot} with no recorded brief, which end not-run" if cannot else ""
    pilot = f", a pilot of {plan.pilot}" if plan.pilot is not None else ""
    spent = f", ${plan.spent_usd:.2f} of it spent before" if plan.spent_usd else ""
    return (
        f"run {plan.run}: arm {plan.arm.name} on host {plan.home.name}, {len(plan.items) - cannot} of "
        f"{len(prepared.keys)} items to run{kept}{unbriefed}{pilot}; budget ${plan.arm.limits.budget_usd:g} at list "
        f"price{spent}"
    )


def _cannot_run(plan: runner.Plan) -> int:
    """The items `plan` holds that cannot run: running the run again would not run them either."""
    return sum(planned.not_run is not None for planned in plan.items)


def _ran_line(ran: runner.Ran) -> str:
    found = ran.findings
    cost = f", ${found.list_cost_usd:.4f}" if found.list_cost_usd is not None else ""
    steps = f", {found.steps} steps" if found.steps is not None else ""
    leaks = f", LEAKS {', '.join(found.leak_paths)}" if found.leak_paths else ""
    return f"  {ran.key}: {found.outcome}{steps}{cost}: {ran.detail}{leaks}"


def _run_summary(plan: runner.Plan, prepared: _Prepared, ran: Sequence[runner.Ran], halted: str | None) -> list[str]:
    every = {**prepared.kept, **{item.key: item.findings for item in ran}}
    outcomes = Counter(found.outcome for found in every.values())
    spent_on = (*every.values(), *prepared.earlier)  # every attempt the run made, set aside or not
    spent = _list_cost(spent_on)
    booked = sum(found.cost_usd or 0.0 for found in spent_on)
    counted = ", ".join(f"{outcome} {outcomes[outcome]}" for outcome in OUTCOMES if outcomes[outcome])
    lines = [f"run {plan.run}: {counted}; ${spent:.2f} at list price, ${booked:.2f} booked"]
    if halted is not None:
        lines.append(f"run {plan.run}: stopped short: {halted}")
    if plan.pilot is not None:
        costs = [found.list_cost_usd or 0.0 for found in every.values() if found.outcome in SCORED_OUTCOMES]
        projected = run_rules.projected_usd(costs, len(prepared.keys) - _cannot_run(plan))
        shown = f"${projected:.2f}" if projected is not None else "unknown: no item ended scored"
        lines.append(f"run {plan.run}: the full run projects to {shown} at list price, from {len(costs)} items")
    if owed := len(prepared.keys) - outcomes["ok"] - outcomes["unparsed"] - _cannot_run(plan):
        lines.append(f"run {plan.run}: {owed} items owed: {prepared.again} again to run them")
    return lines
