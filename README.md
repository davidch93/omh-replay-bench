# omh-replay-bench

Replays OMH's judging roles on frozen field inputs and scores what they find against the maintainer's own later fixes.
It replays the `reviewer` and the `oracle`. It replaces three forked replay kits with one tool, in which every step is
one command: host up, run, match, score, compare, host down.

The method:

- **Inputs.** Each item is the tree at a SHA, plus the brief as it stood then.
- **The role.** One read-only agent, run once per item.
- **The answer key.** Written once from the maintainer's fixes, and reused by every arm.
- **Scoring.** Each item is compared across arms.

## The data rule

This repo holds the engine and none of the data it reads. Field content (code, diffs, labels, transcripts, asks, issue
bodies) lives in a data root outside the repo, named by your config. It never enters a commit, an issue or a pull
request here.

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

Every command is built: `bench guard <path>…`, `bench host`, `bench sets`, `bench run`, `bench runs import`,
`bench match`, `bench score` and `bench compare`.

### One replay, end to end

OMH 4.9.0's shipped reviewer on both answer keys, graded in one round with an old kit's run of the same arm. `<kits>`
is the directory holding the old kits, and `<data>` is your data root. No command makes `suites/` or `arms/`: you write
both.

```sh
# The answer keys and the old runs, once per data root.
uv run bench sets import verifier-replay <kits>/verifier-replay first
uv run bench sets import 2590-replay <kits>/2590-replay second
mkdir -p <data>/suites <data>/arms
printf 'sets = ["first", "second"]\n' > <data>/suites/pooled.toml
uv run bench sets check --suite pooled
uv run bench runs import <kits>/verifier-replay/runs/gpt-1 gpt-1 --set first --round 6 --step-bound 50
uv run bench runs import <kits>/verifier-replay/runs/gpt-1-regrade gpt-1 --set first --round 7
uv run bench runs import <kits>/verifier-replay/runs/gpt62-1 gpt62-1 --set first --round 7 --step-bound 50

# Calibrate the headless matcher before it grades: a person calls, blind, the grades it and a stored round split on.
uv run bench match prep c1 --runs gpt-1 gpt62-1 --set first
uv run bench match import c1 --from 7 --as r7
uv run bench match grade c1 --model claude-opus-5-5 --budget 4 --pilot 2 --jobs 2
uv run bench match grade c1 --model claude-opus-5-5 --budget 20 --jobs 4  # again, until no verdict is owed
uv run bench match draw c1 q1 --by maintainer --split m1 r7 --split m2 r7
#   the maintainer calls each grade in rounds/c1/calibrations/q1/calls.toml, from sheet.md, running nothing else on c1
uv run bench match agree c1 q1 --json                               # the calls against m1, m2 and r7
uv run bench match check c1 --pair m1 r7 --json                     # only after the calls: it prints the drawn grades

# The arm, on its own host. <data>/arms/shipped-4.9.0-gpt61.toml is written from arms/example.toml.
uv run bench host up <data>/arms/shipped-4.9.0-gpt61.toml
uv run bench host check shipped-4.9.0-gpt61
uv run bench run <data>/arms/shipped-4.9.0-gpt61.toml gpt-2 --suite pooled --pilot 2
uv run bench run <data>/arms/shipped-4.9.0-gpt61.toml gpt-2
uv run bench host down shipped-4.9.0-gpt61 --purge

# The new run and the old one, graded in one round by the headless matcher the calibration cleared.
uv run bench match prep r8 --runs gpt-2 gpt-1 --suite pooled
uv run bench match grade r8 --model claude-opus-5-5 --budget 4 --pilot 2 --jobs 2
uv run bench match grade r8 --model claude-opus-5-5 --budget 25 --jobs 4  # again, until no verdict is owed
uv run bench match check r8                                         # every verdict checked; the disputed grades
uv run bench match grade r8 --matcher m3 --model claude-opus-5-5 --budget 10 --jobs 4  # the disputed bundles only
uv run bench match adjudicate r8 --by m3
uv run bench match apply r8
uv run bench score gpt-2 --round r8
uv run bench compare gpt-2 gpt-1 --round r8 --set first
```

## Hosts

An arm runs on a scratch OpenCode host of its own, under the hosts root (by default
`$XDG_STATE_HOME/omh-replay-bench/hosts/`). An arm that pins a model or sets OMH's tier models names one of your
providers, an internal name that stays out of this repo. So the arms you run live beside the runs, in the data
root's `arms/`, and the repo holds only [`arms/example.toml`](arms/example.toml). A host never touches the live
OpenCode service, its store or its config:

- it runs the CLI version its arm names, staged from npm once per version, never your own install;
- it runs with its own `HOME` and XDG homes, and a `PATH` of its `bin/` (the config's `[host] tools`) and the system's
  base utilities, with no `gh`, `glab` or `opencode` of yours on it (`bench run` adds the replay `gh`);
- its `opencode.jsonc` is built from your config's `[host] base` (a JSON file that pins the provider block), OMH's
  plugin entry with the arm's `[omh.options]`, the arm's model pin, and the arm's `[host.overlay]`;
- its store holds exactly one credential row, copied from the live store, which is only ever read: the active API-key
  row of the provider the arm's model pin names (or `[host] credential` for an arm with no pin).

```sh
uv run bench host up <data>/arms/shipped.toml   # --name to run two hosts of one arm
uv run bench host check shipped                 # what it serves: OMH, the agent's model and its prompt's sha256
uv run bench host list
uv run bench host down shipped                  # --purge removes the home and its checkouts too
```

`bench host check` fails when the host serves another CLI, OMH or model than the arm names, and when the arm and your
`[host] base` would now build another `opencode.jsonc` than the host was built with. Only that config shows an edit
to `[omh.options]`, `[host.overlay]` or the base. An arm that differs only in its name or `[limits]` checks clean on
the same host.

`bench host down` stops the server only if its recorded process is still this host's, deletes the credential row,
vacuums the store and checks that the key's bytes are in none of its three files. If they are, it exits 1 and keeps
the home, unless `--purge` was given: then the key goes with the home, and the exit is still 1. A failed `bench host up`
is cleaned up the same way, and keeps the home for its `serve.log`.

## Answer keys

A set is one answer key, under `sets/<set>/` in the data root: `set.toml` (its provenance and scoring policy),
`calls.toml` (the maintainer's calls on ambiguous defects, edited in place), `items/<key>/` and `repos/<name>.git`. A
suite, `suites/<suite>.toml`, lists sets to read together as `sets = ["first", "second"]`.

```sh
uv run bench sets import verifier-replay <kit-dir> first     # re-importing an unchanged kit writes nothing
uv run bench sets import 2590-replay <kit-dir> second
uv run bench sets list
uv run bench sets check first second                         # or: --suite <suite>
```

`bench sets check` parses every file, checks that each item's commits are in its bare clone, and prints the defect
counts under each set's own policy: strict, lenient, and the bucket each defect falls in.

The oracle is replayed on the brief its field quest sent it, which only the field host's store holds.
`bench sets oracle-briefs` imports each item's earliest one, under any of its quests, from the dated snapshots of that
store:

```sh
uv run bench sets oracle-briefs first --store <snapshots>/<date>/opencode.db …   # every dated snapshot
```

- **Where.** Under `briefs/oracle/<set>/` in the data root, never in the set, whose content hash covers every file
  there: each brief as `<key>.md`, exactly as the quest sent it, and `briefs.json`, the quest, the session the call
  started, the call's time and the store's sha256 for each, and the items with none.
- **The stores.** Each is opened immutable and never written. One whose `-wal` holds writes is refused, and so is the
  live store your config names.
- **Checks.** It fails when a quest is in none of the stores given, or two stores hold one dispatch with different
  briefs. Importing the same briefs again writes nothing; different ones are refused (exit 3).

## Running an arm

`bench run` runs an arm's role on each item of the sets it names, on the arm's host, and keeps each item's brief, events
and findings under `runs/<run>/`. It needs your config's `[fields] roots`, where your field repos are checked out, and a
`[prices]` entry for the model the host serves: a run's spend and its budget are reckoned at list price.

```sh
uv run bench host up <data>/arms/shipped.toml
uv run bench run <data>/arms/shipped.toml gpt-2 --suite pooled --pilot 2   # two items, then the run's projected cost
uv run bench run <data>/arms/shipped.toml gpt-2                             # the rest: a run resumes where it stopped
```

- **Each item** gets a fresh checkout under the host's `work/`, holding only the history up to the reviewed head. A
  reviewer's brief is the old kits' own, with every path into the item's field tree pointed at the replay checkout.
  The role's `gh` answers `gh issue view` from the item's issues as they stood when its quest began, and refuses the
  rest.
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
- **An oracle arm** (`role = "oracle"`, `brief = "recorded"`) briefs each item with its recorded brief, as
  `bench sets oracle-briefs` imported it, its paths pointed at the replay checkout the same way. An item whose quests
  never dispatched the oracle ends `not-run`, and the run's first line counts them; a set whose briefs were never
  imported stops the run. The oracle's verdict ends its reply, and a reply in which OMH's own reader would find none,
  such as one cut short or one that goes on past its verdict, ends `unparsed`. A refutation is the item's one finding,
  and each `ok` item's findings file keeps the ruling, `satisfied`, `refuted` or `unchecked`.
- **Each item ends in one outcome:** `ok` or `unparsed` (scored), or `contaminated`, `timeout`, `infra`, `aborted` or
  `not-run`. Running the run again runs only the items that did not end scored, `--force` all of them. It refuses
  (exit 3) when the host no longer serves what the run began on, or when this tool would now brief an item the run
  keeps otherwise than it was briefed. It never writes to a run that a round grades or that was imported, and refuses
  a run another `bench run` is running.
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
  corpora directory. An event that held the host's API key is kept with the key redacted, and named there too.
- **Repeats** are runs: three attempts of an arm are `bench run <arm> gpt-2-1`, `gpt-2-2` and `gpt-2-3`, and
  `bench compare` pools them as one side, `gpt-2-1,gpt-2-2,gpt-2-3`.

## Runs, rounds and scores

A run is one arm's replies to a set's items, under `runs/<run>/`. A round is one grading of runs against the answer
key: `rounds/<round>/matches/<run>/` holds a run's grades in it. A run graded twice keeps one copy of its replies and
has its grades in two rounds.

```sh
uv run bench runs import <kit>/runs/gpt-1 gpt-1 --set first --round 6 --step-bound 50
uv run bench runs import <kit>/runs/gpt-1-regrade gpt-1 --set first --round 7   # a regrade: same findings, new round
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
  that covers its item's set, so a run on a suite shares a round with an imported run on one of its sets, and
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

`bench runs import` reads an old kit's run and never writes to it. It refuses an item whose grades do not fit the answer
key and the findings. A regrade joins its base run only when its findings are the base run's, byte for byte.

`bench score` reports each set and, for a run on several, the sets pooled:

- strict and lenient recall, both while they differ, by class and by severity;
- the buckets no score counts;
- empty and unparsed replies, the items given each ruling where a role rules, and the extras by assessment;
- cost, steps and the step bound;
- the items that ended in an outcome that is not scored, which every recall leaves out.

`bench compare` pairs two runs item by item: an exact sign test, a seeded paired bootstrap of the hit difference, the
defects each run hit, and the cost of each. Every run reads one round, because grades drift between rounds by about as
much as a comparison decides on. With one round shared they use it. With several, name one with `--round`. A round that
did not grade every run is refused.

A side may pool runs of one arm as a comma list, with as many runs on each side:
`bench compare gpt-2-1,gpt-2-2 gpt-1-1,gpt-1-2`. A side's hits on an item are summed over its runs and its defects
counted once a run, so the sign test and the bootstrap still count items. An item is paired only where every run scored
it. The report adds each run's own strict hits, so the spread between runs shows. Runs `bench run` ran on one side must
share every fact a resume would check, the step bound included, or the compare exits 3. An imported run records no
facts and pools with any.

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
