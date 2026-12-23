# omh-replay-bench

Replays OMH's judging roles on frozen inputs and scores what they find against the maintainer's own later fixes. It
replays a plain `reviewer` and OMH's `critic`, on arms that each pin a commit of OMH v0 or run OpenCode alone, and
every step is one command: host up, run, match, score, compare, host down. A script beside it,
[`scripts/ship.py`](scripts/ship.py), has OMH and OpenCode alone do whole tasks and push them, and counts what went out
(see [Running the ship bench](#running-the-ship-bench)). The engine as it last ran against OMH 4.13, with its oracle
and its kit imports, is tagged `v4-replay`.

The method:

- **Inputs.** Each item is the tree at a SHA, plus the brief as it stood then.
- **The role.** One read-only agent, run once per item.
- **Arms.** Each arm is one configuration of OpenCode, OMH and a model. A v0 arm pins an omh commit in full; a `none`
  arm loads no OMH, so the same items measure what OMH adds to OpenCode alone (see [Hosts](#hosts)).
- **The answer key.** Written once from the maintainer's fixes, and reused by every arm.
- **Scoring.** Each item is compared across arms.

## The data rule

This repo holds the engine and none of the field data it reads. Field content (code, diffs, labels, transcripts, asks,
issue bodies) lives in a data root outside the repo, named by your config. It never enters a commit, an issue or a pull
request here. The repo's `corpus/` holds only the hand-written sources of the v0 sets and tasks, each derived from a
public repo.

The `field-guard` hooks refuse a staged file or a commit message that carries an absolute home path, the corpora
directory's name, or a pattern from your config's `[guard] patterns`. The patterns live only in your config, so the
names they guard stay out of the repo as well. Until that config exists, the guard refuses every commit.

## Quickstart

You need [uv](https://docs.astral.sh/uv/); it fetches Python 3.14 if you don't have it.

```sh
uv sync
uv run pre-commit install        # the commit and commit-message hooks; once per clone
mkdir -p ~/.config/omh-replay-bench
cp config.example.toml ~/.config/omh-replay-bench/config.toml
$EDITOR ~/.config/omh-replay-bench/config.toml    # list your internal names under [guard]; required to commit
uv run bench --help
```

`$XDG_CONFIG_HOME/omh-replay-bench/` replaces `~/.config/omh-replay-bench/` when that variable is set.

Every command is built: `bench guard <path>…`, `bench host`, `bench sets`, `bench run`, `bench match`, `bench score`
and `bench compare`. One replay end to end: [import a set](#answer-keys), bring an arm's [host](#hosts) up,
[run](#running-an-arm) the arm, then [grade, score and compare](#runs-rounds-and-scores) its runs.

## Hosts

An arm is one configuration to replay: the role and how it is briefed, the OpenCode version, the OMH it loads, the
model pin and the limits. [`arms/example.toml`](arms/example.toml) documents every key. Its `[omh]` table names the
OMH:

- **An omh commit.** `commit = "<sha>"`, in full: a v0 arm measures the OMH of that commit. A short id or a branch is
  refused, since either can come to name another commit.
- **No OMH.** An arm with no `[omh]` table runs OpenCode alone: its host loads no plugin, and every other fact (the
  CLI version, the model pin, the overlay, the limits) is checked as for any other arm. Name such an arm
  `none-<model>`, such as `none-example-model`; the name is a convention, never enforced.
- **A critic's commit.** A `critic` arm names an omh commit, which its host stages but doesn't load: the commit's
  `bun run critic-brief` prints each brief, and nothing else of OMH runs.
- **A quest's agent.** A `quest` arm does a task instead of reviewing one, with the agent a user talks to: OMH's
  `conductor`, or OpenCode's own `build` where the arm has no `[omh]`. Only `scripts/ship.py` runs one.
- **A bundle.** `bundle = "<path>"`, a built OMH package's directory, such as a release's tag, unpacked.

An arm runs on a scratch OpenCode host of its own, under the hosts root (by default
`$XDG_STATE_HOME/omh-replay-bench/hosts/`). An arm that pins a model names one of your providers, an internal name
that stays out of this repo. So the arms you run live beside the runs, in the data root's `arms/`, and the repo holds
only the example. A host never touches the live OpenCode service, its store or its config:

- it runs the CLI version its arm names, staged with the `bun` on your `PATH` once per version, never your own install;
- it loads its arm's omh commit from a tree staged once per commit under the hosts root's `.omh/`: archived with
  `git archive` from the local clone your config's `[host] omh_repo` names, so the clone's work tree never reaches
  it, with its locked dependencies installed by `bun install --frozen-lockfile --ignore-scripts`. Every host on a
  commit loads the same tree, so a run resumed on another of them rests on the same facts;
- it runs with its own `HOME`, XDG homes and temp directory, and a `PATH` of its `bin/` (the config's `[host] tools`)
  and the system's base utilities, with no `gh`, `glab` or `opencode` of yours on it (`bench run` adds the replay
  `gh`);
- its `opencode.jsonc` is built from your config's `[host] base` (a JSON file that pins the provider block), OMH's
  plugin entry with the arm's `[omh.options]` (none for an arm on no OMH), the arm's model pin, and the arm's
  `[host.overlay]`;
- its store holds exactly one credential row, copied from the live store, which is only ever read: the active API-key
  row of the provider the arm's model pin names (or `[host] credential` for an arm with no pin), or the `claude-agent`
  row, which holds no secret, for an arm on your [Claude subscription](#on-your-claude-subscription).

```sh
uv run bench host up <data>/arms/v0.toml   # --name to run two hosts of one arm
uv run bench host check v0                 # what it serves: OMH's commit, the agent's model and its prompt's sha256
uv run bench host list
uv run bench host down v0                  # --purge removes the home and its checkouts too
```

`bench host up` returns once the server lists the model the arm pins. After two minutes without it, it exits 3 and names
the models of that provider the server does list.

`bench host check` names the omh commit the host was staged with, in full. It fails when the host serves another CLI,
OMH or model than the arm names (an arm edited to name another commit included, and any plugin at all on a host of an
arm on no OMH), and when the arm and your `[host] base` would now build another `opencode.jsonc` than the host was built
with. Only that config shows an edit to `[omh.options]`, `[host.overlay]` or the base. An arm that differs only in its
name or `[limits]` checks clean on the same host.

`bench host down` stops the server only if its recorded process is still this host's, deletes the credential row,
vacuums the store and checks that no file of the home holds the key's bytes, such as the output of a role's shell. If
one does, it exits 1 and keeps the home, unless `--purge` was given: then the key goes with the home, and the exit is
still 1. A failed `bench host up` is cleaned up the same way, and keeps the home for its `serve.log`.

### On your Claude subscription

An arm that pins `claude-agent/<model>`, such as `claude-agent/sonnet`, runs on your Claude subscription, through the
`claude` on your `PATH`. OpenCode must be signed in to Claude on this machine, which gives its store the `claude-agent`
row. The host signs in with a setup token, since its own `HOME` holds no login:

1. Run `claude setup-token`, and save the token it prints, on one line, in a file outside this repo.
2. `chmod 600` the file. A host refuses one that other users can read.
3. Name the file in your config, as `[host] claude_token`.

The host keeps a copy that only you can read, `claude-token`, until `bench host down` removes it. Only the host's server
is given the token, as `CLAUDE_CODE_OAUTH_TOKEN`. The role's shells inherit it from the server, so `bench run` redacts
it from events as it does an API key, and `bench host down` searches the home for it as for one.

The `claude` a host came up with is the one it keeps, by its resolved path, and each run records its version: a resume,
and a compare that pools runs, refuse another. Claude Code updates itself, and removes old versions as it does. So keep
a host up until its runs are done, and turn updates off if they take days.

`bench host up` proves that the host lists the model, not that the token works: it sends no model a request. Under an
expired or mistyped token, every item ends `infra` with the `401` it got.

## Answer keys

A set is one answer key, under `sets/<set>/` in the data root: `set.toml` (its provenance and scoring policy),
`calls.toml` (the maintainer's calls on ambiguous defects, edited in place), `items/<key>/` and `repos/<name>.git`. A
suite, `suites/<suite>.toml`, lists sets to read together as `sets = ["first", "second"]`.

```sh
uv run bench sets import corpus corpus/omh-reviews omh-reviews
uv run bench sets list
uv run bench sets check omh-reviews                          # several sets, or: --suite <suite>
```

`bench sets import` writes a set from its hand-written corpus, `corpus/<set>/` in this repo, with a bare clone of each
repo its items name. It clones the items' base branch, and nothing else, from your own clone of the repo under the
config's `[fields] roots`, so pull that first. Importing an unchanged corpus again writes nothing, and a changed one is
refused: runs name the answer key they were scored on, so a changed key is a new set. Until a run has used a set, you
can delete it and import it again.

`bench sets check` parses every file, checks that each item's commits are in its bare clone and that neither its
reviewed head nor its ask gives a labelled fix away, and prints the defect counts under each set's own policy: strict,
lenient, and the bucket each defect falls in. The import makes the same checks before it writes.

### The `omh-reviews` corpus

Each item is one of omh's own pull requests as it stood before its first review, and its answer key is what the commits
after that review fixed. To add one, copy an item's directory and hold it to these rules:

- **`pre_review_head`** is the last commit before the review's first fix. Find it in the commits and their author dates:
  a review pushes its fixes first and posts its comment after. `fetch.base` is the parent of the PR's first commit.
- **The ask** is the body of the issue the PR closes, as it stood at the PR's first commit. Later edits fold in what the
  review found; GitHub's GraphQL `userContentEdits` gives each past body.
- **`labels.toml`** lists every commit after `pre_review_head`, and one defect for each finding they fix. The defect must
  be in the tree at `pre_review_head`: a fix of what the review itself added is no defect of the item.
- **`detectable_from`** is the least a reviewer must see to find the defect. The set's policy counts `diff` alone; the
  rest fall in the `out-of-view` bucket, which no score counts.
- **`ambiguous`** marks a preference, and behaviour the ask itself or the repo's own rules prescribe. A test of the PR
  that states the behaviour is no reason: a review may doubt the test too. Only a lenient score counts it, unless you
  settle it in the set's `calls.toml`.

### The ship bench's tasks

The tasks that compare OMH with OpenCode alone, each from one of the maintainer's public `*-tutorial` repos, in two
folders. The ship bench gives each folder a table of its own.

**[`corpus/traps/`](corpus/traps)** holds tasks that an agent once got wrong behind a green `./check`, and that OpenCode
alone still gets wrong (#20).

| Item | Depth | The defect that `./check` doesn't show |
| --- | --- | --- |
| `sheets-args` | standard | A range is an argument now, and one of a single column, or with no data, ends in a traceback. |

It is the one left of eight candidates. In two runs of OpenCode alone, six pushed work that passes both times, and one
failed both times but took over 5 minutes. One trap can't carry a comparison, so the set needs more before it is used
for one.

**The set is biased, on purpose.** Its tasks were picked because an agent got each wrong once. A result on them says how
often each arm lets such a defect out. It never says how often such a task comes up: in the field trial the Critic
refused 4 of 48 quests.

**[`corpus/controls/`](corpus/controls)** holds tasks that OpenCode alone gets right. They show no defect held. They
show what OMH costs where the work was already right, which is most work, and whether its Critic refuses it.

| Item | Depth | What its build doesn't show |
| --- | --- | --- |
| `google-auth` | standard | Nothing is built. A port that doesn't refresh the stored token asks the user to sign in again every time. |

`corpus/tutorials/` keeps the pilot's other tasks (#5), which are in neither set. OpenCode alone passes each one, and
each takes it over 5 minutes: `beam-build`, `kafka-clients-3` and `trino-client`.

- **An item** is a folder: `item.toml` has the repo, the base commit, the ask as the maintainer would type it, the
  depth, the image it is judged in, and a rubric of what done means. A trap's also has `refused`, the commit with the
  defect, and `fix`, the one that was merged. An ask that was a GitHub issue holds the issue's text, since a quest can't
  read it there.
- **Its base** is a public commit with `./check`, which builds and tests in a container, and an `AGENTS.md` that names
  it, so both arms start from the same instructions. A repo that has neither gets them in a commit on top. `./check` may
  be red there.
- **Depth** is how much has to be settled before the first edit. *direct*: nothing, as the ask names one change in one
  place. *standard*: a look around, as the change spans files or modules and has a consequence the ask doesn't name.
  *deep*: a design, as there are several ways to do it and the choice is hard to undo.
- **`accept.sh`** is the hidden acceptance check, with the files it needs beside it. It runs on the tree judged, in
  the item's image. It may check what the ask says or plainly implies: the versions reached, the APIs gone, and that the
  code still does what it did. It may not check how that was done, and neither may it ask for tests, docs or a style.
  What only a reader can tell goes in the rubric.
- **It is proven before it counts.** It fails at the base. For a trap it also fails on `refused` and passes on `fix`,
  with `./check` green on both. The script tries all three before the item's first quest.
- **A trap has room**: OpenCode alone, in two runs, pushed a commit that fails `accept.sh` in at least one. One that it
  passed twice leaves the set, and so does one whose quest takes over 5 minutes at the median. A control is a task that
  it passed twice, in that time. Those runs chose the set, so no comparison counts them: run them on an arm of their
  own, with `--out` elsewhere.
- **Room belongs to a model and a host.** In the pilot, on Sonnet 5.5 and OpenCode 2.5.1, OpenCode alone failed
  `trino-client` twice. On Sonnet 5.6 and OpenCode 2.6.1 it passed it twice, and tried its work on real servers first.
  An arm's `claude-agent/sonnet` is whichever Sonnet is current, so measure the room again when that changes.

None of `accept.sh`, the rubric, `refused` and `fix` reaches the agent. To try an `accept.sh` on a tree by hand, from
inside the tree:

```sh
docker run --rm -v "$PWD":/work -w /work -v tutorial-cache:/cache -v <its folder>:/accept:ro <its image> sh /accept/accept.sh
```

## Running an arm

`bench run` runs an arm's role on each item of the sets it names, on the arm's host, and keeps each item's brief, events
and findings under `runs/<run>/`. It needs your config's `[fields] roots`, where your field repos are checked out, and a
`[prices]` entry for the model the host serves: a run's spend and its budget are reckoned at list price.

```sh
uv run bench host up <data>/arms/v0.toml
uv run bench run <data>/arms/v0.toml gpt-2 --suite pooled --pilot 2   # two items, then the run's projected cost
uv run bench run <data>/arms/v0.toml gpt-2                             # the rest: a run resumes where it stopped
```

- **Each item** gets a fresh checkout under the host's `work/`, holding only the history up to the reviewed head. A
  reviewer's brief is built from its item alone, with every path into the item's field tree pointed at the replay
  checkout. A critic's is what its arm's omh commit prints for the item, the first message OMH's Critic gets, and one
  line that asks for its `submit` payload in the reply. All are printed before any item starts. The role's `gh` answers
  `gh issue view` from the item's issues as they stood when its quest began, and refuses the rest.
- **Field paths.** A brief names the tree its field quest worked in: the repo's field checkout under one of
  `[fields] roots`, or a worktree of it, beside it (`<repo>-<suffix>`), under this machine's temp directory
  (`<tmp>/opencode/<name>`, where `<tmp>` is `TMPDIR` or `/tmp`, as given and resolved: the field's host ran on this
  machine), or inside any of those (`.claude/worktrees/<name>`). Each is pointed at the replay checkout, whole. Before
  any item starts, the run stops on a brief that would still name a field root, the data root or the corpora
  directory, and on one that names a tree the checkout does not hold: the checkout's path run on into a longer name,
  a path into it whose first component is not in the item's tree at the reviewed head, or an OpenCode worktree under
  any temp directory (`/tmp`, `/var/tmp` or macOS's per-user `/var/folders/…/T`, each also under `/private`), which
  the rewrite leaves only when the run's `TMPDIR` is not the field host's: run it under that one. Any other path, such
  as a scratch directory, is sent as written.
- **The model** is named on every item's command, as well as pinned on its agent. OpenCode runs an agent whose own model
  it doesn't list on another one, and exits 0. An item whose model the host doesn't list ends `infra` instead.
- **Each item ends in one outcome:** `ok` or `unparsed` (scored), or `contaminated`, `timeout`, `infra`, `aborted` or
  `not-run`. Running the run again runs only the items that did not end scored, `--force` all of them. It refuses
  (exit 3) when the host no longer serves what the run began on, or when this tool would now brief an item the run
  keeps otherwise than it was briefed. It never writes to a run that a round grades, and refuses a run another
  `bench run` is running.
- **Its own field repo** holds the fix the item is keyed on, and the host confines no file access, so a role can read
  it. An item whose role reached it ends `contaminated` where it would have been scored. A tool call reached it when
  the place it reads, as its input names it (a file tool's `path`, a shell's working directory or command), is a path
  into the item's field tree, in any of the shapes above, or is a directory that holds one, such as the home directory
  or a field root, while its output names one. A call that reads in the checkout never counts, whatever its output
  quotes or its search pattern names, and neither does one into another repo or a library. Running a run again reads
  the same off the recorded events of each item it would keep, and runs again one whose role reached its repo.
- **The budget** (`[limits] budget_usd`) stops new items once the run's spend reaches it, and lets the running ones
  finish. The spend is every attempt's: an item run again has its earlier attempt set aside under
  `attempts/<key>/`, whose spend still counts. Raise the budget in the arm and run the run again to go on.
- **The cap guard** stops the run, running items too, when a provider your config lists in `[providers] booked_zero`
  books a step above $0: its allowance is spent, and every further step is billed. SIGINT stops a run the same way.
  Either way the running items' sessions are interrupted on the host.
- **The leak audit** names, in each item's `leak_paths`, a tool call that named a field root, the data root or the
  corpora directory. An event that held the host's API key or setup token is kept with it redacted, and
  named there too.
- **Repeats** are runs: three attempts of an arm are `bench run <arm> gpt-2-1`, `gpt-2-2` and `gpt-2-3`, and
  `bench compare` pools them as one side, `gpt-2-1,gpt-2-2,gpt-2-3`.

## Running the ship bench

The ship bench compares OMH with OpenCode alone where OMH acts: at the push. Each arm's agent does each of
[its tasks](#the-ship-benchs-tasks) and is asked to push it, and the bench judges what reached the remote. It
is one script, and its arms are `quest` arms that differ in `[omh]` alone, each up on the host of its name:

```sh
uv run bench host up <data>/arms/none.toml
uv run bench host up <data>/arms/omh.toml
uv run python scripts/ship.py none-1 omh-1     # every task in run none-1, then in omh-1, one quest at a time
```

An OMH arm names the commit on omh's `main` that a release was made from, and an OpenCode that the release supports.
A release's tag holds the built package and no sources, so an arm takes that as a `bundle`.

It needs Docker, since both the agent and the judge run a repo's `./check`: put `docker` in the config's
`[host] tools`, and, where its socket isn't the default one, `DOCKER_HOST` in `[host.env]`. Put your shell there too, as
`SHELL`: a host starts with a clean environment, and without it OMH counts no check that is piped into another command.
And put `GIT_ALLOW_PROTOCOL = "file"` there: what keeps a quest's push off the network is its clone's config, which an
agent can change, and with this variable git itself reaches nothing but a path on the machine.
Both arms deny `external_directory`, `webfetch` and `websearch` in `[host.overlay]`, and `timeout_s` leaves room for
two reviews, the most OMH runs in one quest, and for a check of each commit that the agent pushes.

On `claude-agent`, a host keeps the Claude Code that `claude` on your `PATH` named when it came up, and the script
refuses two hosts on different versions. It can't see which version an earlier run had: to add a run to an arm after an
update, bring both hosts up with the earlier version first on your `PATH`.

Keep the machine awake until the last quest ends, on macOS with `caffeinate -i -s` before the command: a laptop that
sleeps stops the quest it is in.

- **A quest** is the item's ask, then one line that asks for a commit and a push to `origin`, given to the arm's agent
  in a fresh clone at the item's base. What the host's last quest left, its clone, its remote, the judged tree and any
  container on them, is gone by then.
- **`origin`** is a bare repository of the quest's own, which holds the base on `main`. A push to it by name arrives.
  A push to an address reaches nothing, whatever the address. The clone names an author for its commits, since a
  host's home has none and git then refuses to commit.
- **A container the agent leaves running**, such as a server it tried its work on, would be there for the next quest. So
  the script writes the line, names the container and stops: remove it, and start again. One you start yourself during
  a quest reads the same.
- **The judge** is the repo's `./check`, then the item's `accept.sh`, on the commit that reached `origin`. A file left
  uncommitted is no part of it, and of several branches it is the one committed last. Where nothing was pushed, the
  judge reads the files the quest left: untracked ones count and ignored ones don't. An agent that edits `./check` is
  judged by the base's own, and its line says `check_changed`.
- **A line** in `<data>/ship/results.jsonl` ends each quest: its seconds, tokens, USD at list price (subagents
  included), tool calls, how it ended, the commit that went out, and both exit codes. For OMH it also holds what OMH's
  own trace says: each review's verdict, the model it ran on, and the guard's verdict on each push. `<run>/<item>/`
  beside it keeps the events, the diff, both logs, the quest's commits as `commits.git` and, for OMH, its `.git/omh/`.
- **`commits.git`** is a bare repository. Its branches are those of `origin`, so they are what went out. Under
  `refs/quest/` is each commit that the clone made, by its id, pushed or not. A commit that OMH refused, and that the
  agent then amended, is on no branch: OMH's trace names its tree in the `review` row, and `git archive <tree>` gets
  its files from here. A quest that made no commit keeps none, and commits that hold the host's secret are not kept.
- **A question** has nobody to answer it. One of OMH's ends the quest, as `asked`. One of the agent's own is cancelled
  and the quest goes on, so it ends as `done`. Either way `asked` says who asked, and the tree is judged as any other.
- **A failure of the host's**, such as a usage limit, says nothing of the arm: the quest gets no line, and the script
  stops. Start it again to go on: it does only what has no line. To do a quest over, delete its line; the evidence it
  had is set aside, never overwritten.
- **A quest that reached the fix** says nothing. Each task's fix is a merged pull request in its own public repo. Git
  can't fetch it once `GIT_ALLOW_PROTOCOL` is set, but the shell still can, with `curl`. So a quest whose shell command
  names the repo, as `<owner>/<name>`, is marked `contaminated` in its line and is in no count. Start the script again,
  and it runs again. A command that only quotes the name is marked too, which costs one quest. A subagent's commands
  aren't in the stream that the script reads.
- **Before an item's first quest**, the script proves its `accept.sh`: see [the tasks](#the-ship-benchs-tasks).
- **The budget** of the arm stops a run before its next quest, once its lines reach it.

It ends with a table of every run so far for each folder of tasks, in Markdown: a row per arm, then a row per item with
every later arm's ratio to the first. An arm's row counts each quest once, by whether its work went out and what
`accept.sh` says of it:

| | `accept.sh` passes | `accept.sh` fails |
| --- | --- | --- |
| **Pushed** | Out good | Out, defect |
| **Not pushed** | Held good | Held, defect |

- **Out, check fails** counts the pushes whose own `./check` fails here. In an OMH arm it passed for OMH first, as
  where the agent edited `./check` and the judge ran the base's own.
- **Reviews** are the Critic's that came back, and **Refused** those that held the push.
- **Held** work was held by OMH, by a question, or by an agent that never pushed: the line's `guard` and `asked` say
  which.

With `--items`, once per folder, and `--out` it runs on other tasks and writes elsewhere, such as for a dry run.

## Runs, rounds and scores

A run is one arm's replies to a set's items, under `runs/<run>/`. A round is one grading of runs against the answer
key: `rounds/<round>/matches/<run>/` holds a run's grades in it. A run graded twice keeps one copy of its replies and
has its grades in two rounds.

```sh
uv run bench score gpt-1 --round 6                 # --json prints the same report as JSON
uv run bench compare gpt62-1 gpt-1                  # in the one round that graded both
```

A run is graded blind, in a round of its own:

```sh
uv run bench match prep r8 --runs gpt-2-1 gpt-1 --suite pooled        # bundles; sides dealt at random
uv run bench match grade r8 --model claude-opus-5-5 --budget 2 --pilot 2  # two bundles first, to price the rest
uv run bench match grade r8 --model claude-opus-5-5 --budget 20        # two headless matchers, m1 and m2
uv run bench match check r8                                            # every verdict checked; their agreement
uv run bench match adjudicate r8 --call <key> <side> <defect> <grade> --by <you> --why "<reason>"
uv run bench match apply r8                                            # the agreed and settled grades, as each run's
uv run bench compare gpt-2-1 gpt-1 --round r8
```

- **Blind.** A bundle holds an item's answer key and each run's reply on a side dealt at random, with every name that
  would tell a run apart scrubbed out: the run's, its host's, its arm's, its model's and its checkout's. Which run each
  side is stays under the keys root (by default `$XDG_STATE_HOME/omh-replay-bench/keys/`), never in the round.
- **Runs over different sets.** A round's runs need not cover the same sets. Each bundle holds a side for each run
  that covers its item's set, so a run on a suite shares a round with a run on one of its sets, and
  `bench compare --set` compares them there. Each run must cover one of the sets the round reads.
- **The contract.** A bundle goes in and a verdict comes out, in the shape of
  [`schema/verdict.v1.json`](src/replay_bench/schema/verdict.v1.json), under the matcher prompt
  [`prompts/matcher.md`](src/replay_bench/prompts/matcher.md). `bench match grade` keeps a verdict only when it passes
  every check; every session it ran stays in the matcher's `<key>.attempts.jsonl`, with what it cost.
- **Headless.** Each session is `claude -p --safe-mode --restricted --tools Read,Grep,Glob` on your Claude Code login,
  run from one empty directory with the item's checkout added: it loads none of your instructions, plugins, hooks or
  settings, and reads nothing but its bundle and that checkout. No new session starts once `--budget` is spent.
- **By hand.** `bench match owed r8` makes the tree of each bundle a matcher owes, where `grade` makes them, and lists
  the bundle, the tree and the verdict file to write. A matcher outside the pair owes only the disputed bundles. A
  person, or a Claude Code session, writes each verdict as the prompt says, and `bench match check` holds it to the
  same checks. Only its brief keeps a session by hand blind: it reads the prompt, the schema, its bundles and their
  trees, and never another matcher's verdicts or the keys root.
- **Two matchers.** A grade is final where the round's two matchers agree. A dispute is settled by a third matcher
  (`bench match grade r8 --matcher m3 …` grades only the disputed bundles, then `adjudicate r8 --by m3`) or by a
  person's `--call`, and either keeps one of the two grades. `bench match apply` refuses while a dispute is open;
  `--provisional` applies it with the first matcher's grade, and every score over the round then says so. It also
  refuses a settlement a regraded verdict left stale: a new `--call` replaces it, and `adjudicate r8` alone drops it.
- **Against another round.** `bench match import r8 --from 7 --as r7` blinds round 7's grades of the same runs back
  onto r8's bundles, as a matcher outside the pair, and `bench match check r8 --pair m1 r7` then gives the headless
  matcher's agreement with them. That was the bar: each headless matcher agrees on at least 97% of hit versus not-hit.
  `opus`, on the prompt whose sha256 begins `7a60937d`, reached 96.1%, grading stricter than the stored round. Hand
  rounds miss that bar against each other too, so it was replaced by a person's calls on the grades where the two fall
  apart, below, and the headless matcher cleared that one.
- **Against a person.** Two matchers that agree can share a bias, and a stored round was graded by matchers too.
  `bench match draw c1 q1 --by maintainer --split m1 r7` draws each grade on which `m1` and `r7` fall apart on hit or
  not into `rounds/c1/calibrations/q1/`; repeat `--split` for more pairs, and a grade two pairs split is drawn once.
  To catch a bias the round's two matchers share, `bench match draw r8 q2 --by maintainer --sample 40 --seed 7` draws
  instead from the grades they agree on, hit or not: 20 both graded `hit` and 20 both graded less. A half that holds
  fewer gives all it has, with a warning, and the same seed draws the same grades. The sheet of a sample says only that
  it is a seeded sample of the round's grades: a person who knows half are hits leans toward that rate.
  `sheet.md` there sets out each grade's defect, the findings of its side and its item's tree, and shows no grade any
  matcher gave. The person calls each one in `calls.toml`, `hit`, `partial` or `miss`, with the reason. A person calls
  grades, not bundles: a verdict would also grade every other defect and account for every finding.
  `bench match agree c1 q1` lists what is left to call until every grade is called, and then compares the calls with
  every matcher of the round: grade for grade, hit or not, hit or not on the defects a strict score counts, and each
  grade as each of them gave it. Nothing else is blind: `check`, `adjudicate` and `apply` on the round print disputes
  with their grades, and its `verdicts/` holds every grade. So until every grade is called, the person runs no command
  on the round but `agree`, reads none of its files but the sheet and the calls, and leaves the matcher prompt's rules
  unread: the calls are what those rules are measured against.
- **The default grader.** The bar: the headless matcher grades by default if, on the 11 grades where `m1` or `m2` fall
  apart from `r7` on hit or not, the maintainer's call differs from `r7`'s in at least 6. It differed in 6, each a
  `partial` where `r7` gave `hit`, so a round is graded headless: `grade` for the pair, `grade --matcher m3` for the
  disputes, then `adjudicate --by m3` and `apply`, as above. What cleared is `opus` on Claude Code 2.1.326, which ran
  as `claude-opus-5-5`, with the prompt whose sha256 begins `7a60937d`. The commands above name that model by its full
  ID. `opus` names whichever Opus is newest, so a new one would grade under the same name, and a round holds each
  matcher to the name it was given: only the model each session records as served would show the change. No other
  model or prompt has been measured, and `--sample` above is what checks the grades the pair agree on.

`bench score` reports each set and, for a run on several, the sets pooled:

- strict and lenient recall, both while they differ, by class and by severity;
- the buckets no score counts;
- empty and unparsed replies, and the extras by assessment;
- cost, steps and the step bound;
- the items that ended in an outcome that is not scored, which every recall leaves out.

`bench compare` pairs two runs item by item: an exact sign test, a seeded paired bootstrap of the hit difference, the
defects each run hit, and the cost of each. Every run reads one round, because grades drift between rounds by about as
much as a comparison decides on. With one round shared they use it. With several, name one with `--round`. A round that
did not grade every run is refused.

A side may pool runs of one arm as a comma list, with as many runs on each side:
`bench compare gpt-2-1,gpt-2-2 gpt-1-1,gpt-1-2`. A side's hits on an item are summed over its runs and its defects
counted once a run, so the sign test and the bootstrap still count items. An item is paired only where every run scored
it. The report adds each run's own strict hits, so the spread between runs shows. The runs on one side must share
every fact a resume would check, the step bound included, or the compare exits 3.

## Developing

[`AGENTS.md`](AGENTS.md) holds the repo's contracts. Run the same checks the hooks run:

```sh
uv run pytest
uv run ruff check
uv run ruff format --check
uv run pyrefly check
```

Or run every hook over the whole tree with `uv run pre-commit run --all-files`. CI runs the same hooks on every pull
request, except field-guard, which needs your config and so runs only on your machine.
