"""The typed values every module past the parsers works with: items, labels, findings, matches, bundles, verdicts,
arms, the sets and suites that hold items, the briefs a field quest recorded and where each came from, the records of
runs, of the rounds that grade them and of their grades, the scratch hosts arms run on with what each one serves, the
events a run's role streams, and what a headless matcher session returns. `domain/parse.py` builds them from the files
and the streams; nothing else constructs one from raw data.

Each closed set is a `Literal` alias, with a tuple of its values beside it for the parsers and the reports.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import PurePath
from types import MappingProxyType
from typing import Literal, get_args

type DefectClass = Literal[
    "behaviour", "vacuous-test", "missing-test", "false-claim", "design-premise", "requirement-gap"
]
type Severity = Literal["high", "medium", "low"]
type DetectableFrom = Literal["diff", "tree", "ask", "runtime", "external"]
"""The least a reviewer must see to find a defect: the PR diff, the tree outside it, the ask, a run, or facts from
outside the repo."""
type Origin = Literal["introduced", "carried", "pre-existing"]
"""Judged against the PR's base: the PR made it wrong, kept it wrong in lines it rewrote, or never touched it. A PR
reviewer is scored on the first two; `pre-existing` is reported apart."""
type CommitSource = Literal["maintainer", "omh-qa"]
"""Who made a labelled fix: the maintainer, or a later OMH QA quest."""
type CommitKind = Literal["defect-fix", "cleanup", "scope", "mixed"]
type CommitSide = Literal["pre", "post"]
"""`pre`: the quests' work and what came before it. `post`: every commit after the quests' last own commit, the ones a
labeller reads for fixes."""
type Call = Literal["keep", "drop", "out"]
"""The maintainer's call on an ambiguous defect: a real defect a reviewer should have caught, not a defect, or real but
outside what a PR reviewer could be asked to find."""
type Grade = Literal["hit", "partial", "miss"]
type Assessment = Literal["likely-real", "unclear", "doubtful"]
"""A matcher's view of an extra: a finding no label matches may still be a real defect."""
type Outcome = Literal["ok", "unparsed", "contaminated", "timeout", "infra", "aborted", "not-run"]
"""How one item of a run ended. Only `ok` (findings parsed) and `unparsed` (matched against the raw reply) are
scored. `contaminated`: a reply that would have been scored, from a role that reached its item's own field repo, which
holds the fix the item is keyed on."""
type Ruling = Literal["satisfied", "refuted", "unchecked"]
"""A role's verdict on the criteria its brief carries, where it rules one: the oracle's `satisfied` true, false or
"unchecked"."""
type Role = Literal["reviewer", "oracle"]
type BriefShape = Literal["briefed", "blind", "commit-message", "recorded"]
"""What a role is told about the change. The reviewer's: the quests' done claims, the ask and issues alone, or a fix
commit's message. The oracle's: the brief its field quest sent it."""
type AttemptOutcome = Literal["accepted", "rejected", "failed"]
"""How one headless matcher session on one bundle ended: its verdict kept, its verdict refused by the checks, or no
verdict at all."""
type SettledBy = Literal["matcher", "call"]
"""Who settled a dispute: a third matcher whose verdict agreed with one of the two, or a person's call."""

DEFECT_CLASSES: tuple[DefectClass, ...] = get_args(DefectClass.__value__)
SEVERITIES: tuple[Severity, ...] = get_args(Severity.__value__)
DETECTABLE_FROM: tuple[DetectableFrom, ...] = get_args(DetectableFrom.__value__)
ORIGINS: tuple[Origin, ...] = get_args(Origin.__value__)
COMMIT_SOURCES: tuple[CommitSource, ...] = get_args(CommitSource.__value__)
COMMIT_KINDS: tuple[CommitKind, ...] = get_args(CommitKind.__value__)
COMMIT_SIDES: tuple[CommitSide, ...] = get_args(CommitSide.__value__)
CALLS: tuple[Call, ...] = get_args(Call.__value__)
GRADES: tuple[Grade, ...] = get_args(Grade.__value__)
ASSESSMENTS: tuple[Assessment, ...] = get_args(Assessment.__value__)
OUTCOMES: tuple[Outcome, ...] = get_args(Outcome.__value__)
SCORED_OUTCOMES: tuple[Outcome, ...] = ("ok", "unparsed")
RULINGS: tuple[Ruling, ...] = get_args(Ruling.__value__)
ROLES: tuple[Role, ...] = get_args(Role.__value__)
BRIEF_SHAPES: tuple[BriefShape, ...] = get_args(BriefShape.__value__)
ATTEMPT_OUTCOMES: tuple[AttemptOutcome, ...] = get_args(AttemptOutcome.__value__)
SETTLED_BY: tuple[SettledBy, ...] = get_args(SettledBy.__value__)

ROLE_AGENTS: Mapping[Role, str] = MappingProxyType({"reviewer": "reviewer", "oracle": "oracle"})
"""The host agent each role runs as: the agent a model pin applies to, and the one `bench host check` reads."""
ROLE_SHAPES: Mapping[Role, tuple[BriefShape, ...]] = MappingProxyType(
    {"reviewer": ("briefed", "blind", "commit-message"), "oracle": ("recorded",)}
)
"""The brief shapes each role can be given: an arm names one of its role's."""

type JsonValue = str | int | float | bool | list[JsonValue] | dict[str, JsonValue] | None

type Spot = tuple[str, str, str]
"""Where a grade is in a round: the item key, the side and the defect id."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Quest:
    """One OMH quest the item replays: the user's `ask` and the orchestrator's closing `done_claim`."""

    id: str
    ask: str
    done_claim: str
    model: str | None = None
    """The quest's model. Only the first set records it."""
    later_user_messages: tuple[str, ...] = ()
    """What the user said after the ask. Only the second set records it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Issue:
    """An issue the ask names, with its body as it stood when the quest began, never as it is now."""

    number: int
    title: str
    body_at_quest_start: str
    created: str | None = None
    """When the issue was opened, as the forge wrote it: the replay `gh` answers `createdAt` with it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ItemCommit:
    oid: str
    side: CommitSide
    headline: str
    body: str
    merge: bool | None = None
    """None where the item does not say: the first set records it for `post` commits only."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Item:
    """One replayed PR: the tree at `pre_review_head`, branched from `fetch_base`, and the brief as it stood then."""

    key: str
    repo: str
    head_ref: str
    base_ref: str
    pre_review_head: str
    fetch_base: str
    pr_body: str
    """The PR description as it is now: it may carry edits made after the review being replayed."""
    quests: tuple[Quest, ...]
    issues: tuple[Issue, ...]
    commits: tuple[ItemCommit, ...]
    directory: str | None = None
    """The first set only: the field checkout the item was read from."""
    after_commits: tuple[str, ...] | None = None
    """The first set only: the oids a labeller read for fixes. The second set derives them from `commits`' sides."""
    quest_start_ms: int | None = None
    """The second set only: when the opening quest began, in Unix milliseconds."""
    note: str | None = None
    """The second set only: how the item was derived."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LabelledCommit:
    oid: str
    source: CommitSource
    kind: CommitKind
    note: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Defect:
    """What was wrong at `pre_review_head` that a later commit fixed: one entry of the answer key."""

    id: str
    statement: str
    where: tuple[str, ...]
    class_: DefectClass
    severity: Severity
    detectable_from: DetectableFrom
    origin: Origin
    fixed_by: tuple[str, ...]
    """Abbreviated oids of the `LabelledCommit`s that fixed it."""
    evidence: str
    ambiguous: bool
    """Possibly a preference, absent at `pre_review_head`, or scope written as a fix: the maintainer's call decides."""
    ambiguity: str


@dataclass(frozen=True, slots=True, kw_only=True)
class LabelSet:
    """One item's answer key, written once from the maintainer's fixes and reused by every arm."""

    key: str
    labeler: str
    commits: tuple[LabelledCommit, ...]
    defects: tuple[Defect, ...]
    no_defect_reason: str | None = None


type Calls = Mapping[tuple[str, str], Call]
"""A set's calls, by item key and defect id. A defect with no entry has no call."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Policy:
    """How a set is scored, beside the calls: a set keeps the policy its answer key was labelled under."""

    fixer_sources: tuple[CommitSource, ...]
    """A defect counts only when a commit from one of these sources fixed it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Provenance:
    """Where a set came from, as its import recorded it."""

    kind: str
    """The importer that read the source."""
    source: str
    """The source's absolute path when it was imported."""
    imported: date
    source_hash: str
    """The sha256, in hex, of the set as imported, `set.toml` aside: what the import took from the source. An import
    of a source that would yield the same hash writes nothing."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SetInfo:
    """A set's `set.toml`. Its id is its directory's name, so the file does not repeat it."""

    description: str
    provenance: Provenance
    policy: Policy


@dataclass(frozen=True, slots=True, kw_only=True)
class Suite:
    """An ordered list of sets, read together. Their item keys must be unique across the suite."""

    sets: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Dispatch:
    """A `subagent` call in a field host's store that started a session: the brief it sent, to which agent, and when."""

    agent: str
    session: str
    """The session the call started."""
    called_ms: int
    """When the call was made, from the call's own `time.created`, in Unix milliseconds."""
    prompt: str
    """The brief exactly as the caller wrote it. The started session's first message adds the host's preamble."""


@dataclass(frozen=True, slots=True, kw_only=True)
class BriefSource:
    """Where an item's recorded brief came from: the quest session whose call sent it, the session the call started,
    the call's time, and the sha256 of the store it was read from."""

    key: str
    quest: str
    dispatch: str
    called_ms: int
    store_sha256: str


@dataclass(frozen=True, slots=True, kw_only=True)
class BriefsRecord:
    """A role's `briefs.json` beside a set's recorded briefs. An item of the set is either under `briefs`, with its
    brief in `<key>.md`, or in `no_dispatch`: none of its quests started the role's agent in any store searched."""

    searched: tuple[str, ...]
    """The sha256 of every store searched, in the order given."""
    briefs: tuple[BriefSource, ...]
    no_dispatch: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Finding:
    """One defect a role reported. `severity` is the role's own, absent where its reply gave none."""

    id: str
    statement: str
    where: tuple[str, ...]
    severity: Severity | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Findings:
    """One item's result in a run. `findings` is None exactly when the outcome is not `ok`: an `unparsed` reply is
    matched against `raw`, and the unscored outcomes have nothing to match."""

    outcome: Outcome
    findings: tuple[Finding, ...] | None
    raw: str = ""
    cost_usd: float | None = None
    """Cost as the provider booked it, which is $0 on an allowance plan."""
    list_cost_usd: float | None = None
    """Cost at the provider's list price. The old kits never recorded it."""
    tokens_in: int | None = None
    tokens_out: int | None = None
    steps: int | None = None
    seconds: float | None = None
    leak_paths: tuple[str, ...] = ()
    """Tool-call inputs or outputs that named a field root or the corpora directory."""
    ruling: Ruling | None = None
    """An `ok` item's ruling, where its role rules one. A pass and an `unchecked` both hold no finding, so only this
    tells them apart."""

    def __post_init__(self) -> None:
        # The parser refuses a file that breaks this rule, naming the field. It is held here too because the runner
        # builds these from an event stream, and a value that broke it would be written to a file the parser then
        # refuses, after the spend.
        if (self.outcome == "ok") != (self.findings is not None):
            holds = "a findings list" if self.findings is not None else "no findings list"
            raise ValueError(f"{self.outcome!r} with {holds}: only an ok item has findings")


@dataclass(frozen=True, slots=True, kw_only=True)
class KitImport:
    """Where files taken from an old kit came from, as their import recorded it."""

    source: str
    """The kit directory's absolute path when it was imported."""
    imported: date


@dataclass(frozen=True, slots=True, kw_only=True)
class RunSet:
    """A set a run or a round covers. A score reads the set as it is now, so a call made since the run moves the score,
    and the content hash recorded here tells the report that it moved."""

    id: str
    content_hash: str
    """The set's content hash when the run was recorded."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RunFacts:
    """What a run ran on, as `bench run` read it from the host before the first item: the configuration every item
    of the run shares, so a run resumed on a host that serves another is refused."""

    arm: str
    """The arm file's absolute path when the run began."""
    arm_sha256: str
    role: Role
    brief: BriefShape
    host: str
    opencode: str
    """The version the host's CLI reports."""
    omh: OmhRelease | HostBundle
    config_sha256: str
    """The sha256 of the host's generated `opencode.jsonc`: OMH's options and the overlay show in nothing else."""
    agent: str
    model: str | None
    """The role's agent's model, as the host serves it: `provider/model`, with `#variant` where it names one."""
    system_sha256: str | None
    tool_commit: str | None
    """This tool's git commit when the run began, None where it does not run from a git checkout."""
    started: date


@dataclass(frozen=True, slots=True, kw_only=True)
class RunManifest:
    """A run's `manifest.json`. Its id is its directory's name."""

    sets: tuple[RunSet, ...]
    made: KitImport | RunFacts
    """How the run came to be: imported from an old kit, or run by `bench run`."""
    step_bound: int | None = None
    """The most steps the role could take, where it is known: an item that took that many was cut off."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Usage:
    """What a run's steps took: the cost the provider booked, and the tokens by kind. A step's own, or a sum."""

    booked_usd: float = 0.0
    input: int = 0
    output: int = 0
    reasoning: int = 0
    cache_read: int = 0
    cache_write: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            booked_usd=self.booked_usd + other.booked_usd,
            input=self.input + other.input,
            output=self.output + other.output,
            reasoning=self.reasoning + other.reasoning,
            cache_read=self.cache_read + other.cache_read,
            cache_write=self.cache_write + other.cache_write,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Price:
    """A model's list price, in dollars per million tokens. Reasoning tokens are priced as output."""

    input: float
    output: float
    cache_read: float
    cache_write: float


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolCall:
    """A `tool_use`'s call, as text."""

    input: str
    """What the role sent the tool, as JSON."""
    reads: str
    """Where the call reads, as its input names it under `parse.TOOL_PLACES`, on lines of their own. A search's
    `pattern` or `include` is not among them: it names what to find, not where."""
    output: str
    """What came back: the tool's output, then its error, on lines of their own."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Event:
    """One line of `opencode run --format json`, reduced to what a run records. At most one of `step`, `text`,
    `tool` and `error` is set, by the event's `type`; an event of any other type sets none."""

    type: str
    session: str | None
    step: Usage | None = None
    """A `step_finish`'s cost and tokens."""
    text: str | None = None
    """A `text` part, whole: the last one is the reply."""
    tool: ToolCall | None = None
    error: str | None = None
    """An `error` event's message: the session failed, as when the server or the provider could not be reached."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Applied:
    """Grades `bench match apply` wrote from a round's verdicts: where the round's two matchers agreed, and where they
    disagreed, the grade a settlement kept."""

    matchers: tuple[str, str]
    applied: date
    settled: int
    """Disputes a settlement decided."""
    unsettled: int
    """Disputes applied with the first matcher's grade under `--provisional`, no settlement made."""

    @property
    def provisional(self) -> bool:
        """Whether a grade of the round is not final: every score over it says so."""
        return self.unsettled > 0


@dataclass(frozen=True, slots=True, kw_only=True)
class GradesInfo:
    """A round's `grades.json` for one run: where that run's grades in the round came from."""

    made: KitImport | Applied


@dataclass(frozen=True, slots=True, kw_only=True)
class RoundManifest:
    """A round `bench match prep` made: its `manifest.json`. Its id is its directory's name. A round that holds only
    grades imported with a kit's run has none."""

    runs: tuple[str, ...]
    sets: tuple[RunSet, ...]
    matchers: tuple[str, str]
    """The pair whose agreement makes a grade final. Any other matcher of the round only settles their disputes."""
    prepped: date
    tool_commit: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Assignment:
    """Which run each side of a round's bundles is: the round's blinding key, kept under the keys root, away from every
    path a matcher is pointed at. The seed it was drawn from is kept with it, not in the round, for the same reason."""

    seed: int
    sides: Mapping[str, Mapping[str, str]]
    """By item key, each side's run."""


@dataclass(frozen=True, slots=True, kw_only=True)
class MatcherRecord:
    """A matcher `bench match grade` runs: headless Claude Code on one model, with one prompt and one schema. A matcher
    with no record is a manual one, whose verdicts a person or a session wrote by hand."""

    model: str
    """As `--model` named it: an alias moves with Claude Code's releases, so each attempt records what served it."""
    claude: str
    """The version the CLI reports."""
    prompt_sha256: str
    schema_sha256: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Attempt:
    """One headless session's grading of one bundle: a line of its matcher's `<key>.attempts.jsonl`."""

    outcome: AttemptOutcome
    detail: str
    seconds: float
    cost_usd: float | None = None
    """What the session reports it cost, at list price."""
    turns: int | None = None
    session: str | None = None
    models: tuple[str, ...] = ()
    """The models the session's usage names: what served it, whatever alias it was asked for."""
    problems: tuple[str, ...] = ()
    """Why a `rejected` verdict was refused."""
    output: JsonValue = None
    """A `rejected` session's structured output, as it gave it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Settlement:
    """One disputed grade settled: which of the pair's two grades stands, who said so and why. It records the dispute
    as it stood, so a verdict that changes after it leaves it stale instead of settling another dispute unseen."""

    key: str
    side: str
    defect: str
    grades: tuple[Grade, Grade]
    """The pair's grades, in the round's matcher order."""
    final: Grade
    """One of `grades`."""
    by: str
    """The matcher, or the person who made the call."""
    settled_by: SettledBy
    why: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Sample:
    """How a calibration sampled the grades its round's pair agree on, hit or not: half from those both graded `hit`,
    half from those both graded less."""

    matchers: tuple[str, str]
    """The round's pair."""
    size: int
    """The grades asked for: even. A half the round holds fewer of gives all it has, so fewer may be drawn."""
    seed: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Calibration:
    """Grades drawn from a round for a person to call blind: the round's `calibrations/<calibration>/calibration.json`.
    Its id is its directory's name. It is drawn by `splits` or by a `sample`, exactly one."""

    by: str
    """Who calls them: compared with each matcher as one more, and never one the round holds."""
    splits: tuple[tuple[str, str], ...] = ()
    """The pairs of the round's matchers it drew from: every grade on which a pair's two fall apart on hit or not."""
    sample: Sample | None = None
    spots: tuple[Spot, ...]
    """The grades drawn, each once, in the round's order of bundles, sides and defects."""
    drawn: date
    tool_commit: str | None

    def __post_init__(self) -> None:
        if bool(self.splits) == (self.sample is not None):
            raise ValueError("a calibration is drawn by splits or by a sample: exactly one")


@dataclass(frozen=True, slots=True, kw_only=True)
class SpotCall:
    """A person's call on one drawn grade, from a calibration's `calls.toml`."""

    grade: Grade | None
    """None until it is called."""
    why: str


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionResult:
    """The result `claude -p --output-format json` prints when a session ends, reduced to what a matcher records."""

    subtype: str
    """`success`, or the kind of error that ended the session."""
    is_error: bool
    structured_output: JsonValue
    """The object the session gave through `--json-schema`, None where it gave none."""
    text: str
    """The session's last text, which carries its error where it failed."""
    cost_usd: float | None
    turns: int | None
    session: str | None
    models: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class GradedDefect:
    """A matcher's grade of one labelled defect, citing the findings that reach it."""

    id: str
    verdict: Grade
    findings: tuple[str, ...]
    note: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Extra:
    """A finding that matches no label. It is not a false alarm until the maintainer says so."""

    finding: str
    note: str
    assessment: Assessment
    why: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Match:
    """One run's grades on one item: a run's `<key>.match.json`, and each side of a verdict."""

    defects: tuple[GradedDefect, ...]
    extra: tuple[Extra, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class BundleDefect:
    """A labelled defect as a matcher sees it: without the origin, reach, fixers or ambiguity a score is filtered by."""

    id: str
    statement: str
    where: tuple[str, ...]
    class_: DefectClass
    severity: Severity
    evidence: str


@dataclass(frozen=True, slots=True, kw_only=True)
class BundleSide:
    """One blinded run's findings on the item. `side` is one capital letter and names no run. `findings` is None for
    a reply that held no parseable findings, which is matched against `raw`."""

    side: str
    findings: tuple[Finding, ...] | None
    raw: str = ""
    note: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class Bundle:
    """What a matcher grades: one item's answer key and the runs' findings, on sides assigned at random."""

    key: str
    defects: tuple[BundleDefect, ...]
    sides: tuple[BundleSide, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class SideMatch:
    side: str
    match: Match


@dataclass(frozen=True, slots=True, kw_only=True)
class Verdict:
    """A matcher's grades on one bundle, side by side, in the shape `schema/verdict.v1.json` holds it to."""

    sides: tuple[SideMatch, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class OmhRelease:
    version: str
    """A published OMH version, which the host loads from the OMH npm cache."""


@dataclass(frozen=True, slots=True, kw_only=True)
class OmhBundle:
    dist: PurePath
    """A built OMH `dist/`, such as a prompt candidate's branch build. `config.load_arm` makes it absolute."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Limits:
    """What bounds a run: every item's wall clock, the run's spend at list price, and its fan-out."""

    timeout_s: float
    budget_usd: float
    """No new item starts once the run's spend at list price reaches it; the items already running finish."""
    jobs: int = 1


_EMPTY_TABLE: Mapping[str, JsonValue] = MappingProxyType({})


@dataclass(frozen=True, slots=True, kw_only=True)
class Arm:
    """One configuration to replay: a role, briefed one way, on one OpenCode host serving one OMH. Prices are not an
    arm's: they are facts about a provider, so they belong once in the config, not in each arm."""

    name: str
    role: Role
    brief: BriefShape
    opencode: str
    """The OpenCode CLI version the scratch host runs."""
    omh: OmhRelease | OmhBundle
    limits: Limits
    model: str | None = None
    """A `provider/model` pin, applied as the host's `agents.<agent>.model`, so only the model moves."""
    omh_options: Mapping[str, JsonValue] = _EMPTY_TABLE
    """OMH's plugin options, as the host's plugin entry passes them: the field's tier models and budgets."""
    overlay: Mapping[str, JsonValue] = _EMPTY_TABLE
    """Merged last into the host's generated `opencode.jsonc`, as written."""


@dataclass(frozen=True, slots=True, kw_only=True)
class HostBundle:
    """The OMH build a host serves: its own copy of an arm's bundle, taken at `bench host up`, so a rebuild of the
    branch cannot change a host that is running."""

    source: str
    """The arm's `dist/` the copy was taken from."""
    tree_hash: str
    """The sha256 over the copy's files, which `bench host check` compares with the arm's bundle as it is now."""


@dataclass(frozen=True, slots=True, kw_only=True)
class HostCredential:
    """The one credential row a host took from the live store: the provider it is for and the row's id."""

    integration: str
    id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class HostServer:
    url: str
    pid: int
    """The server's process id, which is also its process group's: `bench host down` stops the group."""


@dataclass(frozen=True, slots=True, kw_only=True)
class HostRecord:
    """A host's `host.json`, written by `bench host up` and kept current by `bench host down`. Its name is its home
    directory's name."""

    arm: str
    """The arm file's absolute path at `bench host up`: the arm `bench host check` reads unless it is given another."""
    arm_sha256: str
    opencode: str
    """The OpenCode CLI version the host was staged with."""
    omh: OmhRelease | HostBundle
    base_sha256: str
    """The sha256 of the config base the host's `opencode.jsonc` was built on."""
    config_sha256: str
    """The sha256 of the host's generated `opencode.jsonc`, as written."""
    credential: HostCredential | None = None
    """The credential row the host's store holds, until `bench host down` has removed it and proved it gone."""
    server: HostServer | None = None
    """The server `bench host up` started, until `bench host down` stops it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ServedPlugin:
    """A plugin the host reports from `GET /api/plugin`. A plugin that failed to load names no `id`."""

    source: str
    """`builtin`, `package` (an npm spec) or `local` (a path)."""
    status: str
    """`active` once loaded; `failed`, with `error`, when its load threw."""
    id: str | None = None
    target: str | None = None
    """The npm spec of a `package` plugin."""
    version: str | None = None
    """The version of a `package` plugin, as npm resolved it."""
    path: str | None = None
    """The path of a `local` plugin."""
    error: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ServedAgent:
    """An agent the host reports from `GET /api/agent`, reduced to the facts a run's configuration rests on."""

    id: str
    model: str | None
    """`provider/model`, with `#variant` where the host names one: the spelling a model pin uses."""
    system_sha256: str | None
    """The sha256 of the agent's `system` prompt, as the host serves it; None for an agent it serves none for, as
    2.4.2 does for its own `build`, `general`, `plan` and `compaction`."""
    steps: int | None = None
    """The agent's step bound, where it has one."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Served:
    """What a running host serves, as `bench host check` reads it."""

    opencode: str
    """The version the host's CLI reports."""
    plugins: tuple[ServedPlugin, ...]
    agents: tuple[ServedAgent, ...]
