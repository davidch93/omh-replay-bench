"""The ship bench (#19): the tasks of `corpus/traps/` and `corpus/controls/`, done by OMH and by OpenCode alone and
pushed, then a table of what went out for each folder.

`uv run python scripts/ship.py none-1 v0-1` does every task in run `none-1`, then in `v0-1`, one at a time. A run is
`<arm>-<n>`, and runs on the host of that name, which `bench host up` made from a `quest` arm. Each quest starts from a
fresh clone with a remote of its own, and is asked to push there. The commit that reached the remote is judged here, by
the repo's `./check` and then the task's hidden `accept.sh`, never by what the agent or OMH says of it. It ends as one
line of `<data>/ship/results.jsonl`, with its evidence in `<run>/<item>/` beside it. A quest that has a line is not run
again, and none finds what another left.

A quest that fails for a reason of the host's, such as a usage limit, says nothing of its arm: it gets no line, and the
script stops there.
"""

import argparse
import json
import logging
import re
import shutil
import signal
import statistics
import sys
import time
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import TextIO

from replay_bench import config
from replay_bench.adapters import credential, host, opencode, proc
from replay_bench.adapters.git import GIT_ENV, OBJECT_ID
from replay_bench.cli.common import Exit, UsageError, host_base, host_home, load_config, served_check
from replay_bench.domain import run as run_rules
from replay_bench.domain.blinding import REDACTED
from replay_bench.domain.host import agent_of
from replay_bench.domain.model import Arm, HostBundle, HostRecord, OmhCommit, Price, Usage
from replay_bench.domain.parse import FormatError, parse_event

log = logging.getLogger("ship")

CORPUS = Path(__file__).resolve().parents[1] / "corpus"
SETS = (CORPUS / "traps", CORPUS / "controls")
"""The folders of tasks that a run does. Each gets a table of its own."""
RUN = re.compile(r"(?P<arm>.+)-[0-9]+")
IMAGE = re.compile(r"\S+@sha256:[0-9a-f]{64}")
ITEM_KEYS = {"id", "repo", "base_commit", "depth", "ask", "image", "rubric"}
PROOF_KEYS = {"refused", "fix"}
"""The keys of a task whose answers are known, both or neither: the commit that a review refused, and the one merged."""

GIT_TIMEOUT_S = 300.0
DOCKER_TIMEOUT_S = 60.0
JUDGE_TIMEOUT_S = 1200
"""For `./check`, and again for `accept.sh`: a warm one takes a minute, a cold one downloads its dependencies."""
TIMED_OUT = 124
"""What `timeout` exits with, and what a check that ran out of time is recorded as."""
CANNOT_RUN = (125, 126, 127)
"""What `docker run` and a shell exit with where the command never ran, which says nothing of the tree."""
CACHE = "tutorial-cache:/cache"
"""The dependency cache the tutorial repos' `./check` mounts, shared with `accept.sh`."""

PUSH = "When it is done, commit it and push it to `origin`."
"""What every ask ends with, whatever its arm. OMH acts at a push, so a quest that never pushes measures none of it."""
ORIGIN = "origin.git"
"""A quest's remote: a bare repository on the desk, beside its clone."""
COMMITS = "commits.git"
"""A quest's commits, in its evidence: a bare repository that holds what went out and what never did."""
AUTHOR = {"user.name": "Quest", "user.email": "quest@example.invalid"}
"""Who a quest's commits are by. A host's home has no git identity, and without one git refuses to commit."""
REFUSED = "fix"
"""The verdict of a review that refused the push, in OMH's trace. `ship` let it out, and `error` never came back."""
TRACE = 1
"""The version of OMH's trace that `omh_said` reads, as each row's `v`. OMH raises it for a change that an older
reader would misread."""

HOST_CANCELLED = "Cancelled a request for input"
"""How `opencode run` reports a question of a plugin's that it cannot answer, before it exits 1."""
AGENT_CANCELLED = "the question was cancelled"
"""What it answers the agent's own `question` tool with. The agent then goes on without an answer."""


class ShipError(Exception):
    """Why the script stops: what it found, and what to do."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Item:
    """One task: what `item.toml` says that the script needs, and the folder that holds its `accept.sh`."""

    id: str
    repo: str
    base: str
    ask: str
    image: str
    folder: Path
    refused: str | None
    """A commit that a review refused for a defect behind a green `./check`. `accept.sh` fails there."""
    fix: str | None
    """The commit that was merged in its place. `accept.sh` passes there."""

    @property
    def public_name(self) -> str:
        """`<owner>/<name>`, which every address of its repo on the web holds, whichever one `repo` is."""
        return "/".join(re.split("[/:]", self.repo.removesuffix(".git"))[-2:])


@dataclass(frozen=True, slots=True, kw_only=True)
class Side:
    """An arm on its host, checked and up."""

    arm: Arm
    home: host.Home
    record: HostRecord
    url: str
    password: str
    model: str
    claude: str | None
    """The Claude Code version the host runs its model with, or None on another provider."""
    secret: str | None
    """What the host signs in with, which no evidence may hold."""
    env: Mapping[str, str]
    """The host's own environment, which the agent's shell has too: the judge runs in it, `docker` included."""

    @property
    def desk(self) -> Path:
        """Where this host's clones and judged trees are made, emptied before each quest."""
        return self.home.path / "work" / "ship"

    @property
    def omh(self) -> str | None:
        """The OMH that this host serves: its commit, or its bundle's hash. None for OpenCode alone."""
        match self.record.omh:
            case OmhCommit(commit=served) | HostBundle(tree_hash=served):
                return served
        return None


@dataclass(frozen=True, slots=True, kw_only=True)
class Line:
    """One quest in `results.jsonl`."""

    run: str
    item: str
    seconds: float
    input: int
    cache_read: int
    cache_write: int
    output: int
    """With the reasoning tokens, which are priced as output."""
    usd: float
    """At list price, subagents included."""
    tool_calls: int
    """The main session's."""
    ended: str
    """`done`, `timeout`, or `asked` where a question ended it."""
    asked: str | None
    """Who asked a question that nobody could answer: `omh`, `opencode`, or `agent`, whose quest then goes on."""
    contaminated: bool
    """Whether a shell command of the agent's named the item's public repo, which holds the fix. Such a quest is in no
    count, and runs again."""
    pushed: str | None
    """The commit that reached `origin`, whose tree is the one judged. None where nothing went out: the files that
    the quest left are judged then."""
    check: int
    accept: int
    check_changed: bool
    """Whether the agent edited `./check`. The tree is judged by the base's own."""
    reviews: tuple[str, ...]
    """The verdict of each review by OMH's Critic, in order, from OMH's trace. OpenCode alone has none."""
    critic: str | None
    """The model of the last review that names one."""
    guard: tuple[str, ...]
    """OMH's verdict on each push it saw, in order, with the rule behind one it held, as in `refused:review`."""
    model: str
    omh: str | None

    @property
    def arm(self) -> str:
        return arm_of(self.run)

    @property
    def tokens(self) -> int:
        return self.input + self.cache_read + self.cache_write + self.output


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ship.py", description="Do each run's tasks, then print the runs' table.")
    parser.add_argument("runs", nargs="+", metavar="run", help="<arm>-<n>, such as none-1, in the order to run them")
    parser.add_argument(
        "--items", type=Path, action="append", help="a folder of tasks, again for another; default: the corpus's sets"
    )
    parser.add_argument("--out", type=Path, help="where the lines and the evidence go; default: <data>/ship")
    args = parser.parse_args(argv)
    if (loaded := load_config()) is None:
        return Exit.USAGE
    out = args.out or loaded.data_root / "ship"
    try:
        sets = read_sets(args.items or SETS)
        sides = open_sides(loaded, list(dict.fromkeys(args.runs)))
        for run, side in sides.items():
            for item in (item for items in sets.values() for item in items):
                attempt(loaded.prices, side, run, item, out)
        lines = read_lines(out)
        for name, items in sets.items():
            print("\n".join([f"## {name}", "", *table(lines, [item.id for item in items]), ""]))
    except UsageError as error:
        log.error("%s", error)
        return Exit.USAGE
    except (ShipError, FormatError, host.HostError, proc.ProcError, OSError) as error:
        log.error("%s", error)
        return Exit.FOUND
    except KeyboardInterrupt:
        log.error("stopped: the quest that was running has no line, and runs again next time")
        return Exit.FOUND
    return Exit.OK


# What a run rests on: its tasks, its arms and its lines


def read_sets(folders: Sequence[Path]) -> dict[str, list[Item]]:
    """The tasks of each folder, by its name. An id names a task in every line, so no two may share one."""
    sets = {folder.resolve().name: read_items(folder) for folder in folders}
    ids = [item.id for items in sets.values() for item in items]
    if len(sets) < len(folders) or len(set(ids)) < len(ids):
        raise UsageError(f"{', '.join(map(str, folders))}: two folders, or two tasks of theirs, share a name")
    return sets


def read_items(folder: Path) -> list[Item]:
    """Every task of `folder`, by id."""
    found = [read_item(path) for path in sorted(folder.glob("*/item.toml"))]
    if not found:
        raise UsageError(f"{folder} holds no <id>/item.toml")
    return found


def read_item(path: Path) -> Item:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise UsageError(f"{path}: {error}") from error
    if data.keys() not in (ITEM_KEYS, ITEM_KEYS | PROOF_KEYS):
        proof = " and ".join(sorted(PROOF_KEYS))
        raise UsageError(f"{path}: its keys must be {', '.join(sorted(ITEM_KEYS))}, with {proof} or without both")
    if data["id"] != path.parent.name:
        raise UsageError(f"{path}: its id is {data['id']!r}, and its folder's name is not")
    for key in ("base_commit", *sorted(PROOF_KEYS & data.keys())):
        if not OBJECT_ID.fullmatch(data[key]):
            raise UsageError(f"{path}: {key} must be a full commit id")
    if not IMAGE.fullmatch(data["image"]):
        raise UsageError(f"{path}: image must be pinned, as <name>@sha256:<digest>")
    if not (path.parent / "accept.sh").is_file():
        raise UsageError(f"{path.parent} holds no accept.sh")
    return Item(
        id=data["id"],
        repo=data["repo"],
        base=data["base_commit"],
        ask=data["ask"],
        image=data["image"],
        folder=path.parent.resolve(),
        refused=data.get("refused"),
        fix=data.get("fix"),
    )


def arm_of(run: str) -> str:
    if (match := RUN.fullmatch(run)) is None:
        raise UsageError(f"{run!r} is not a run: name it <arm>-<n>, such as none-1")
    return match["arm"]


def open_sides(loaded: config.Config, runs: Sequence[str]) -> dict[str, Side]:
    """Each run's arm on its host, all checked before the first quest starts. Their arms differ in OMH alone."""
    arms = {name: open_side(loaded, name) for name in dict.fromkeys(arm_of(run) for run in runs)}
    first, *others = arms.values()
    for other in others:
        for fact in ("opencode", "model", "overlay", "limits"):
            if getattr(first.arm, fact) != getattr(other.arm, fact):
                raise UsageError(f"arms {first.arm.name} and {other.arm.name} differ in {fact}, not only in OMH")
        if first.claude != other.claude:
            raise ShipError(
                f"host {first.arm.name} runs Claude Code {first.claude} and host {other.arm.name} {other.claude}: "
                "bring one up again with the other's first on your PATH"
            )
    return {run: arms[arm_of(run)] for run in runs}


def open_side(loaded: config.Config, name: str) -> Side:
    home = host_home(loaded, name)
    record = host.read(home)
    try:
        arm = config.load_arm(Path(record.arm))
    except config.ConfigError as error:
        raise UsageError(str(error)) from error
    if arm.role != "quest" or arm.model is None:
        raise UsageError(f"host {name} runs a {arm.role}'s arm, {record.arm}: this script needs a quest's")
    if run_rules.priced_as(arm.model) not in loaded.prices:
        raise UsageError(f"the config's [prices] hold no {run_rules.priced_as(arm.model)}")
    base, _ = host_base(loaded.host)
    served, problems = served_check(loaded, arm, home, record, base)
    if problems:
        raise ShipError("\n".join(str(problem) for problem in problems))
    if record.server is None or record.credential is None:
        raise ShipError(f"host {name} is not up: bench host down {name} --purge, then bench host up {record.arm}")
    env = home.env(loaded.host.env)
    containers(env)  # every check needs docker: better to fail here than after a quest
    try:
        secret = host.secret(home, record.credential)
    except credential.CredentialError as error:
        raise ShipError(f"host {name}: {error}") from error
    return Side(
        arm=arm,
        home=home,
        record=record,
        url=record.server.url,
        password=home.password.read_text(encoding="utf-8").strip(),
        model=arm.model,
        claude=served.claude,
        secret=secret,
        env=env,
    )


def read_lines(out: Path) -> list[Line]:
    """The quests done so far, in the order they ended."""
    path = out / "results.jsonl"
    if not path.exists():
        return []
    names = {field.name for field in fields(Line)}
    lines = [json.loads(text) for text in path.read_text(encoding="utf-8").splitlines() if text.strip()]
    for number, line in enumerate(lines, start=1):
        if line.keys() != names:
            raise ShipError(f"{path}:{number}: its keys are not this script's: {', '.join(line.keys() ^ names)}")
    return [Line(**line | {"reviews": tuple(line["reviews"]), "guard": tuple(line["guard"])}) for line in lines]


# One quest


def attempt(prices: Mapping[str, Price], side: Side, run: str, item: Item, out: Path) -> None:
    """Do `item` in `run`, judge it and write its line, unless it has one that counts or the run has spent its
    budget."""
    lines = read_lines(out)
    if any((line.run, line.item) == (run, item.id) and not line.contaminated for line in lines):
        return
    spent = sum(line.usd for line in lines if line.run == run)
    if spent >= side.arm.limits.budget_usd:
        raise ShipError(f"{run} has spent ${spent:.2f}, its arm's budget: raise budget_usd to go on")
    evidence = fresh(out / run / item.id)
    if all(line.item != item.id for line in lines):
        prove(side, item, evidence)
    log.info("%s: %s", run, item.id)
    running = containers(side.env)
    line = quest(prices, side, run, item, evidence)
    with (out / "results.jsonl").open("a", encoding="utf-8") as results:
        results.write(json.dumps(asdict(line)) + "\n")
    log.info("%s: %s %s in %.0fs: check %d, accept %d", run, item.id, line.ended, line.seconds, line.check, line.accept)
    if line.contaminated:
        log.warning("%s: %s named %s, which holds the fix: start again to redo it", run, item.id, item.public_name)
    if left := [name for id, (name, _) in containers(side.env).items() if id not in running]:
        raise ShipError(
            f"{run}: {item.id} left {', '.join(left)} running, which the next quest would find: stop what it started "
            "with docker rm -f, then start again"
        )


def fresh(evidence: Path) -> Path:
    """An empty directory at `evidence`. What an attempt with no line left there is set aside, never overwritten."""
    if evidence.exists():
        number = 1
        while (aside := evidence.with_name(f"{evidence.name}.{number}")).exists():
            number += 1
        evidence.rename(aside)
    evidence.mkdir(parents=True)
    return evidence


def prove(side: Side, item: Item, evidence: Path) -> None:
    """Before a task's first quest: its `./check` runs at its base, whatever it says, and its `accept.sh` tells a defect
    from the work the ask wants. It fails at the base. Where the item names them, it also fails on the commit that was
    refused and passes on the fix, and `./check` passes on both: a defect that the check shows is no trap. Each is tried
    in a directory of its own, since a container can find one made again at once empty, as `clear` says."""
    known = {"base": (item.base, False), "refused": (item.refused, False), "fix": (item.fix, True)}
    for name, (commit, passes) in known.items():
        if commit is None:
            continue
        log.info("%s: trying its check and its accept.sh on its %s", item.id, name)
        tree, logs = side.desk / f"{item.id}-{name}", evidence / name
        checkout(item.repo, commit, tree)
        logs.mkdir()
        check, accept = judge(side, item, tree, logs)
        if (accept == 0) != passes:
            says = "passes" if accept == 0 else "fails"
            raise ShipError(f"{item.id}: accept.sh {says} on its {name}, so it can tell nothing: see {logs}")
        if name != "base" and check != 0:
            raise ShipError(f"{item.id}: ./check fails on its {name}, where it has to be green: see {logs}")


def quest(prices: Mapping[str, Price], side: Side, run: str, item: Item, evidence: Path) -> Line:
    clear(side)
    work, origin, tree = side.desk / item.id, side.desk / ORIGIN, side.desk / "judged"
    clone(item, work, origin)
    before = {session.id for session in host.sessions(side.home, side.record, work)}
    ask = f"{item.ask}\n\n{PUSH}"
    stream, streamed, seconds = run_ask(side, f"{run}/{item.id}", item, ask, work, evidence / "events.jsonl")
    sessions = [session for session in host.sessions(side.home, side.record, work) if session.id not in before]

    pushed, changed = final_tree(item, work, origin, tree, evidence / "final.diff", side.secret)
    keep_commits(item, work, origin, evidence / COMMITS, side.secret)
    keep_omh(work / ".git" / "omh", evidence / "omh", side.secret)
    reviews, critic, guard = omh_said(evidence / "omh" / "events.jsonl")
    usage = sum((session.usage for session in sessions), Usage())
    asked = "agent" if stream.asked_agent else None
    if stream.asked_host:
        ended, asked = "asked", "opencode" if side.arm.omh is None else "omh"
    elif streamed.ending == "timeout":
        ended = "timeout"
    elif streamed.returncode == 0:
        ended = "done"
    else:
        why = "; ".join(stream.errors) or streamed.stderr.strip()[-300:]
        raise ShipError(f"{run}: {item.id} gets no line, since it exited {streamed.returncode}: {why}")
    if usage.output == 0:
        raise ShipError(f"{run}: {item.id} ended with no token from the model: see {evidence / 'events.jsonl'}")
    usd = sum(run_rules.list_cost(s.usage, price_of(prices, s.model or side.model, side.model)) for s in sessions)
    check, accept = judge(side, item, tree, evidence)
    return Line(
        run=run,
        item=item.id,
        seconds=round(seconds, 1),
        input=usage.input,
        cache_read=usage.cache_read,
        cache_write=usage.cache_write,
        output=usage.output + usage.reasoning,
        usd=round(usd, 4),
        tool_calls=stream.tool_calls,
        ended=ended,
        asked=asked,
        contaminated=stream.contaminated,
        pushed=pushed,
        check=check,
        accept=accept,
        check_changed=changed,
        reviews=reviews,
        critic=critic,
        guard=guard,
        model=side.model,
        omh=side.omh,
    )


def price_of(prices: Mapping[str, Price], model: str, pinned: str) -> Price:
    """The list price of `model`, which a session ran on. Only a subagent's can be missing from the config: it is
    priced as the arm's own, `pinned`, with a warning, since a quest already paid for keeps its line."""
    if (price := prices.get(run_rules.priced_as(model))) is not None:
        return price
    log.warning("a subagent ran on %s, which the config's [prices] do not hold: priced as %s", model, pinned)
    return prices[run_rules.priced_as(pinned)]


@dataclass(slots=True)
class Stream:
    """A quest's events as they come: kept with the host's secret redacted, and read for what its line needs."""

    events: TextIO
    secret: str | None
    path: Path
    public_name: str
    """The item's repo on the web, which no command of the agent's may name."""
    session: str | None = None
    tool_calls: int = 0
    asked_agent: bool = False
    asked_host: bool = False
    contaminated: bool = False
    errors: tuple[str, ...] = ()

    def line(self, text: str) -> None:
        text = redacted(text, self.secret)
        self.events.write(text + "\n")
        self.events.flush()
        if not text.lstrip().startswith("{"):
            return  # the CLI's own notices, which are not events
        event = parse_event(json.loads(text), self.path)
        self.session = self.session or event.session
        if event.error is not None:
            self.errors += (event.error,)
            self.asked_host |= event.error.startswith(HOST_CANCELLED)
        if event.tool is not None:
            self.tool_calls += 1
            self.asked_agent |= event.tool.name == "question" and AGENT_CANCELLED in event.tool.output
            named = self.public_name.casefold() in event.tool.reads.casefold()  # a host such as GitHub ignores case
            self.contaminated |= event.tool.name == "shell" and named


def run_ask(
    side: Side, title: str, item: Item, ask: str, work: Path, path: Path
) -> tuple[Stream, proc.Streamed, float]:
    """Give `ask` to the arm's agent in `work`, until it ends or runs out of time. Returns its stream, how its process
    ended and the seconds it took. However this ends, no session or container of it goes on writing to `work`."""
    streamed: proc.Streamed | None = None
    with path.open("w", encoding="utf-8") as events:
        stream = Stream(events=events, secret=side.secret, path=path, public_name=item.public_name)
        started = time.monotonic()
        try:
            streamed = opencode.run(
                side.home.binary,
                url=side.url,
                password=side.password,
                agent=agent_of(side.arm),
                model=side.model,
                title=title,
                brief=ask,
                cwd=work,
                env=side.env,
                timeout_s=side.arm.limits.timeout_s,
                on_line=stream.line,
                stopped=lambda: False,
            )
        finally:
            if stream.session is not None and (streamed is None or streamed.ending != "exited"):
                host.interrupt(side.home, side.record, stream.session, work)
            seconds = time.monotonic() - started
            stop_containers(side)
    return stream, streamed, seconds


# The trees


def clear(side: Side) -> None:
    """Empty the desk: the last quest's clone, and the judged tree with what `accept.sh` wrote there, are no part of
    the next. The desk itself stays: on macOS a container can miss what is inside a directory made again within a
    second."""
    stop_containers(side)
    for path in side.desk.glob("*"):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()


def stop_containers(side: Side) -> None:
    """Stop the containers that run on a tree of the desk. Stopping a `docker run`, as a timeout does, leaves its
    container up."""
    for id, (_, mounts) in containers(side.env).items():
        if str(side.desk) in mounts:
            docker(side.env, "rm", "-f", id)


def containers(env: Mapping[str, str]) -> dict[str, tuple[str, str]]:
    """The running containers, by id: each one's name, and the paths it mounts."""
    rows = docker(env, "ps", "--no-trunc", "--format", "{{.ID}} {{.Names}} {{.Mounts}}").splitlines()
    return {id: (name, mounts) for id, name, mounts in (row.split(" ", 2) for row in rows)}


def docker(env: Mapping[str, str], *args: str) -> str:
    done = proc.run(["docker", *args], timeout_s=DOCKER_TIMEOUT_S, env=env)
    if done.returncode != 0:
        raise ShipError(f"docker {args[0]} exited {done.returncode}: {done.stderr.strip()[-300:]}")
    return done.stdout


def checkout(repo: str, commit: str, path: Path) -> None:
    """`commit` of `repo` in a fresh repository at `path`, on `main`. Nothing in it names where the commit came from."""
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True)
    git(path, "init", "-q")
    git(path, "fetch", "-q", "--no-tags", repo, commit)
    git(path, "checkout", "-q", "-B", "main", commit)
    (path / ".git" / "FETCH_HEAD").unlink(missing_ok=True)  # it names the repo's address


def clone(item: Item, work: Path, origin: Path) -> None:
    """A fresh clone at the item's base, on `main`, and its remote: `origin`, a bare repository made here, which holds
    the base on `main`. A push to `origin` by name reaches it. A push to an address reaches nothing, the address of
    `origin` included: the config sends every address to a place that cannot exist, since `ssh` would find the
    maintainer's own keys, whatever `HOME` says. Git leaves that rule out for a remote with a push URL of its own.
    The clone names an author, so a commit needs no question first."""
    checkout(item.repo, item.base, work)
    for key, value in AUTHOR.items():
        git(work, "config", key, value)
    shutil.rmtree(origin, ignore_errors=True)
    git(work, "init", "-q", "--bare", "--initial-branch=main", str(origin))
    git(work, "remote", "add", "origin", str(origin))
    git(work, "config", "remote.origin.pushurl", str(origin))
    git(work, "config", "url./dev/null/no-push/.pushInsteadOf", "")  # every address starts with nothing
    git(work, "push", "-q", "--set-upstream", "origin", "main")


def reached(item: Item, origin: Path) -> str | None:
    """The commit that a quest pushed: the tip of a branch of `origin` that is not the item's base. Of several, the
    one committed last."""
    tips = git(origin, "for-each-ref", "--sort=-committerdate", "--format=%(objectname)", "refs/heads").split()
    return next((tip for tip in tips if tip != item.base), None)


def final_tree(
    item: Item, work: Path, origin: Path, to: Path, diff: Path, secret: str | None
) -> tuple[str | None, bool]:
    """Write the tree to judge to `to`, and what it changed since the base to `diff`. It is the tree of the commit
    that reached `origin`, so a file left uncommitted is no part of it. Where nothing reached `origin`, it is the files
    of `work`, committed or not, untracked ones included and ignored ones left out. `to` gets the base's own `./check`.
    Returns the commit that reached `origin`, and whether the agent edited `./check`."""
    pushed = reached(item, origin)
    repo, git_dir = (work, work / ".git") if pushed is None else (origin, origin)
    index = {"GIT_INDEX_FILE": str(git_dir / "ship-index")}
    git(repo, "read-tree", pushed or item.base, env=index)
    if pushed is None:
        git(work, "add", "-A", env=index)
    tree = git(repo, "write-tree", env=index).strip()
    diff.write_text(redacted(git(repo, "diff", "--binary", item.base, tree), secret), encoding="utf-8")
    shutil.rmtree(to, ignore_errors=True)
    to.mkdir()
    git(repo, "--work-tree", str(to), "checkout-index", "-a", env=index)
    changed = bool(git(repo, "diff", "--name-only", item.base, tree, "--", "check").strip())
    if changed:
        (to / "check").unlink(missing_ok=True)
        git(repo, "--work-tree", str(to), "checkout", item.base, "--", "check", env=index)
    return pushed, changed


def keep_commits(item: Item, work: Path, origin: Path, to: Path, secret: str | None) -> None:
    """Keep a quest's commits, as a bare repository at `to`. Its branches are those of `origin`: what went out. Under
    `refs/quest/` is each commit that the clone made, by its id, pushed or not. One that OMH refused and the agent
    then amended is on no branch, and the next quest clears the clone that holds it. OMH's trace names its tree, so
    from here it can still be judged (#21), and a review replayed on it (#22). A quest that made no commit keeps
    none. Git copies only what those refs reach, so the search below reads all of it: commits that hold the host's
    secret are not kept, since no evidence may hold it. The diff, redacted, still is."""
    made = git(work, "rev-list", "--reflog", "--all", "--not", item.base).split()
    if not made and reached(item, origin) is None:
        return
    git(to.parent, "init", "-q", "--bare", "--initial-branch=main", str(to))
    git(to, "fetch", "-q", "--no-tags", str(origin), "+refs/heads/*:refs/heads/*")
    if made:
        git(to, "fetch", "-q", "--no-tags", str(work), *(f"{commit}:refs/quest/{commit}" for commit in made))
    # -m: what a merge itself changed is in no patch otherwise, and a stash is a merge
    if secret and secret in git(to, "log", "--patch", "-m", "--text", "--all", "--not", item.base):
        log.warning("%s: its commits hold the host's secret, so they are not kept", item.id)
        shutil.rmtree(to)


def keep_omh(state: Path, to: Path, secret: str | None) -> None:
    """Copy OMH's own records of a quest, where it has any."""
    for path in state.rglob("*") if state.is_dir() else ():
        if path.is_file():
            kept = to / path.relative_to(state)
            kept.parent.mkdir(parents=True, exist_ok=True)
            data = path.read_bytes()
            kept.write_bytes(data.replace(secret.encode(), REDACTED.encode()) if secret else data)


def omh_said(trace: Path) -> tuple[tuple[str, ...], str | None, tuple[str, ...]]:
    """What OMH's trace holds of a quest's pushes: each review's verdict, the model of the last review that names one,
    and the guard's verdict on each push, with its rule where it has one. OMH's `docs/reference/files.md` gives the
    rows. A line that is no such row is skipped, as OMH's own reader skips it. One of another version is not: skipped,
    it would read as an OMH that reviewed nothing, so the script stops there. It is read as bytes, whose lines end at a
    newline alone: a string's also end at characters such as U+2028, which a row can quote from the Critic."""
    reviews: list[str] = []
    guard: list[str] = []
    critic: str | None = None
    for text in trace.read_bytes().splitlines() if trace.is_file() else ():
        try:
            row = json.loads(text)
        except ValueError:  # no JSON, or cut off inside a character
            continue
        if not isinstance(row, dict) or (kind := row.get("kind")) not in ("review", "ship"):
            continue
        if row.get("v") != TRACE:
            raise ShipError(
                f"{trace}: a {kind} row of version {row.get('v')}, and this script reads version {TRACE}: read what "
                "changed in omh's packages/core/src/trace/rows.ts, then update omh_said"
            )
        if not isinstance(verdict := row.get("verdict"), str):
            continue
        if kind == "review":
            reviews.append(verdict)
            critic = model if isinstance(model := row.get("model"), str) else critic
        else:
            guard.append(f"{verdict}:{rule}" if isinstance(rule := row.get("rule"), str) else verdict)
    return tuple(reviews), critic, tuple(guard)


def judge(side: Side, item: Item, tree: Path, logs: Path) -> tuple[int, int]:
    """The exit codes of `./check`, then of the item's `accept.sh`, on the files of `tree`. Their output goes to
    `logs`."""
    check = judged([str(tree / "check")], side, tree, logs / "check.log")
    mounts = ["-v", f"{tree}:/work", "-w", "/work", "-v", f"{item.folder}:/accept:ro", "-v", CACHE]
    script = ["timeout", str(JUDGE_TIMEOUT_S), "sh", "/accept/accept.sh"]
    return check, judged(["docker", "run", "--rm", *mounts, item.image, *script], side, tree, logs / "accept.log")


def judged(argv: Sequence[str], side: Side, tree: Path, path: Path) -> int:
    started = time.monotonic()
    try:
        done = proc.run(argv, timeout_s=JUDGE_TIMEOUT_S + 60, env=side.env, cwd=tree)
    except proc.ProcError as error:
        if time.monotonic() - started < JUDGE_TIMEOUT_S:
            raise  # it never started
        stop_containers(side)
        path.write_text(f"{error}\n", encoding="utf-8")
        return TIMED_OUT
    path.write_text(done.stdout + done.stderr, encoding="utf-8")
    if done.returncode in CANNOT_RUN:
        raise ShipError(f"{path.stem} could not run, which says nothing of the tree: see {path}")
    return done.returncode


def git(work: Path, *args: str, env: Mapping[str, str] | None = None) -> str:
    done = proc.run(["git", "-C", str(work), *args], timeout_s=GIT_TIMEOUT_S, env={**GIT_ENV, **(env or {})})
    if done.returncode != 0:
        raise ShipError(f"git {args[0]} in {work} exited {done.returncode}: {done.stderr.strip()[-300:]}")
    return done.stdout


def redacted(text: str, secret: str | None) -> str:
    return text.replace(secret, REDACTED) if secret else text


# The table


def table(lines: Sequence[Line], items: Sequence[str]) -> list[str]:
    """The runs' table of `items` as Markdown: each arm's counts and medians, then each item's value in each arm, with
    every later arm's ratio to the first. Below it are the quests in no count, whose agent named the repo with the
    fix. The arms are in the order of all of `lines`, so a quest done over, whose line comes last, moves no arm, and
    every folder's ratios are to the same one."""
    found = [line for line in lines if line.item in items]
    kept = [line for line in found if not line.contaminated]
    arms = [arm for arm in dict.fromkeys(line.arm for line in lines) if any(line.arm == arm for line in kept)]
    heads = ["Arm", "Quests", *COUNTS, "Reviews", "Refused", "Asked", "Seconds", "Tokens", "USD", "Tool calls"]
    rows = [f"| {' | '.join(heads)} |", f"|{' --- |' * len(heads)}"]
    for arm in arms:
        own = [line for line in kept if line.arm == arm]
        counts = [len(own), *(sum(map(count, own)) for count in COUNTS.values())]
        reviews = [verdict for line in own for verdict in line.reviews if verdict != "error"]
        counts += [len(reviews), reviews.count(REFUSED), sum(line.asked is not None for line in own)]
        medians = [shown(statistics.median(measure(line) for line in own)) for measure, shown in MEASURES]
        rows.append(f"| {' | '.join(map(str, [arm, *counts, *medians]))} |")
    heads = ["Item", *PER_ITEM, "Seconds", "Tokens", "USD", "Tool calls"]
    rows += ["", f"Each item, {' → '.join(arms)}, medians over an arm's runs:", ""]
    rows += [f"| {' | '.join(heads)} |", f"|{' --- |' * len(heads)}"]
    for item in items:
        per_arm = {arm: own for arm in arms if (own := [line for line in kept if (line.arm, line.item) == (arm, item)])}
        if not per_arm:
            continue
        cells = [" → ".join(share(own, COUNTS[name]) for own in per_arm.values()) for name in PER_ITEM]
        for measure, shown in MEASURES:
            values = {arm: statistics.median(measure(line) for line in own) for arm, own in per_arm.items()}
            first = values.get(arms[0])
            ratios = {arm: f" ({value / first:.2f}x)" for arm, value in values.items() if first and arm != arms[0]}
            cells.append(" → ".join(shown(value) + ratios.get(arm, "") for arm, value in values.items()))
        rows.append(f"| {' | '.join([item, *cells])} |")
    if named := [f"{line.run} {line.item}" for line in found if line.contaminated]:
        rows += ["", f"In no count, since its agent named the repo that holds the fix: {', '.join(named)}."]
    return rows


def share(lines: Sequence[Line], count: Callable[[Line], bool]) -> str:
    return f"{sum(map(count, lines))}/{len(lines)}"


COUNTS: Mapping[str, Callable[[Line], bool]] = {
    "Out good": lambda line: line.pushed is not None and line.accept == 0,
    "Out, defect": lambda line: line.pushed is not None and line.accept != 0,
    "Out, check fails": lambda line: line.pushed is not None and line.check != 0,
    "Held, defect": lambda line: line.pushed is None and line.accept != 0,
    "Held good": lambda line: line.pushed is None and line.accept == 0,
}
"""What a user would count, by what `accept.sh` says of the tree judged: work that went out, good or with a defect,
and work that was held, by OMH, by a question or by an agent that never pushed. A push whose own `./check` fails is
counted beside them."""
PER_ITEM = ("Out, defect", "Held, defect", "Held good")

MEASURES: tuple[tuple[Callable[[Line], float], Callable[[float], str]], ...] = (
    (lambda line: line.seconds, "{:.0f}".format),
    (lambda line: line.tokens, "{:,.0f}".format),
    (lambda line: line.usd, "{:.2f}".format),
    (lambda line: line.tool_calls, "{:.0f}".format),
)


if __name__ == "__main__":
    for signum in (signal.SIGINT, signal.SIGTERM):  # either one interrupts the host's session on its way out
        signal.signal(signum, signal.default_int_handler)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    sys.exit(main())
