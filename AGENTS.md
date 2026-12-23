# AGENTS.md: omh-replay-bench

These are the contracts for anyone, agent or human, who changes this repo. When a change breaks one of these rules on
purpose, update the rule in the same commit.

## Field content is never committed

- **What counts as field content:** the code, diffs, labels, transcripts, asks, and issue or PR bodies of a field repo.
  It lives in the data root outside this repo, and never enters a commit, an issue or a PR here, quoted or paraphrased.
- **What the repo holds:** the engine, its docs, `config.example.toml`, `arms/example.toml`, synthetic test fixtures,
  versioned prompts, `scripts/`, and `corpus/`: the hand-written sources of the v0 sets and the ship bench's tasks (#2,
  #3, #20). Everything in `corpus/` derives from public repos, so field content still never enters the repo. Nothing
  else. An arm you run names your providers, so it lives in the data root's `arms/`.
- **What the guard refuses.** `field-guard` (`src/replay_bench/guard.py`, also `bench guard <path>…`) runs through
  pre-commit on every staged file and on the commit message. It reads what git records: a symlink's target path, and
  a message only down to git's scissors line. It refuses three things: an absolute home path, the corpora directory's
  name, and each `[guard] patterns` entry in your config.
- **No config, no pass.** Without the config the guard refuses every file (exit 3), because the internal names it
  guards are listed only there. A machine with no internal names declares `patterns = []`.
- **Internal names stay out.** Internal repo, organization and host names go in that config and nowhere in the repo,
  not even as a guard pattern.
- **Exemptions.** A line that has to carry a mark ends with `# field-guard: allow <reason>`. Exempt a line, never a
  whole file, and never commit with `--no-verify`.

## Runtime

- Python 3.14 via uv. At runtime the tool uses the standard library only (`dependencies = []`).
- A new runtime dependency needs a measured reason in its PR. Dev tools go in the `dev` dependency group.
- Machine paths, credentials and internal names come from the config, which lives in the XDG config home and is
  never committed.

## Layers (`src/replay_bench/`)

| Layer | Where | May import |
| --- | --- | --- |
| domain | `domain/` | itself and the stdlib. No I/O, clock, environment or subprocess. |
| roles | `roles/` | domain |
| adapters | `adapters/` | domain and `proc.py`. `host.py` may also import `claude.py`, `credential.py` and `git.py`, `checkout.py` `git.py`, and `corpus.py` `git.py` and `store.py`. |
| app | `config.py` | domain |
| | `report.py` | domain: it renders scores, comparisons, a round's check, and a calibration's sheet and agreement, and reads nothing |
| | `guard.py` | the stdlib |
| | `runner.py` | domain, roles and adapters: it runs one arm's items, from the plan `cli/run.py` builds |
| | `matcher.py` | domain and adapters: it grades a round's owed verdicts, from the plan `cli/match.py` builds |
| | `cli/` | everything: it is the composition root. A command's module imports `cli/common.py` and no other command's |

- **Subprocesses.** Only `adapters/proc.py` calls `subprocess`. It passes argv lists, sets a timeout on every call,
  gives a clean environment, closes stdin or feeds a streamed child the one text its caller hands it, and starts each
  child in its own process group. Nothing uses `shell=True`.
- **Environment.** Only `config.py` and `adapters/proc.py` read `os.environ` or resolve the home directory. Every
  other module receives typed values.
- **Held by ruff.** Its banned-API rule (`TID251`) refuses the calls behind the two rules above anywhere else under
  `src/`. `pyproject.toml` lists them and exempts `config.py`, `adapters/proc.py`, `tests/`, and `corpus/`, whose
  scripts run in the judge's container. A path written as `Path("~").expanduser()` gets past it, so review still owns
  that spelling.
- **Composition.** Only `cli/` wires adapters together, `runner.py` the ones an item of a run needs, and `matcher.py`
  the ones a matcher's session needs. Each command is one module under `cli/`: its parser builder `add`, its handlers,
  and the helpers and constants only it uses. `cli/common.py` holds what two or more of them use, and nothing else;
  `cli/__init__.py` holds `main`, `build_parser` and `bench guard`.
- **Seams.** A seam becomes a `typing.Protocol` when its second implementation lands, and not before. There is no
  registry, plugin loader or base-class hierarchy: a new implementation is a new module plus one line in the `cli/`
  module that uses it, and a new command is a module under `cli/` plus one call to its `add` in `build_parser`.

## The ship bench (`scripts/ship.py`)

- **One file, outside the engine.** It calls the adapters and `cli/common.py`, and nothing under `src/` imports it. The
  ban on `subprocess` and `os.environ` holds there too. What it shows to be worth keeping moves into `src/`.
- **Its own formats.** It reads `item.toml` and writes `results.jsonl` itself, with no `schema_version`: a line whose
  keys aren't the script's is refused. It reads OMH's trace as omh's `docs/reference/files.md` gives it, and skips a
  line that is no row. At a `review` or `ship` row of a version it doesn't know, it stops.
- **Arms differ in OMH alone.** An OMH arm's commit doesn't move while its runs are compared: another commit is
  another arm.
- **A quest finds nothing of another's**: no clone, remote, judged tree or running container. The dependency cache is
  the one thing they share.
- **A push reaches the quest's own remote and nothing else.** Only `origin`, by name, takes one. Every address goes
  nowhere, the address of `origin` included. That rule is the clone's config, so a remote that an agent gives a push
  URL of its own gets past it. `GIT_ALLOW_PROTOCOL = "file"` in `[host.env]` closes that: git then reaches no network.
- **What went out is what the remote holds.** The judge reads the commit there, never what the agent, OMH's trace or
  the work tree says was pushed.
- **Every commit of a quest is kept, pushed or not.** `commits.git` holds the remote's branches as its own, so what
  went out stays told apart, and each commit of the clone under `refs/quest/`. A commit that was held is half of what
  the bench compares, and the next quest clears the clone that made it.
- **Nothing of the judge's reaches an agent**: not `accept.sh`, the files beside it, the rubric or the known answers,
  in the ask, the clone or the repo's history. A quest whose shell named the item's public repo, where the fix is
  merged, is in no count.
- **An `accept.sh` is proven before it counts.** It fails at its base. A trap's also fails on the commit that was
  refused and passes on the one that was merged, which `item.toml` names, so the script tries them itself. A task with
  no known answers has a solution written by hand. It checks what the ask says or plainly implies, never how that was
  done.
- **The runs that chose the set are in no comparison.** A trap stays because OpenCode alone failed it in them, so to
  count them again would favour the other arm.

## Outcomes, formats and the CLI

- **Per-item outcomes.** Every item in a run ends in exactly one typed `Outcome`: `ok`, `unparsed`, `contaminated`,
  `timeout`, `infra`, `aborted` or `not-run`. Only `ok` and `unparsed` are scored, and an item whose role reached its
  own field repo, which holds its fix, is never scored. A failure on one item becomes that item's outcome and the run
  goes on. It is never swallowed, and it never leaves a row missing: every item a run planned ends
  with its findings file. An item run again has its earlier attempt set aside first, never overwritten, and a run's
  budget counts every attempt's spend.
- **Versioned JSON.** Every JSON file the tool writes carries `schema_version`. A reader treats a missing version as
  v1 and refuses a higher major version.
- **Parsed at the boundary.** Every JSON file, and every arm, set and suite TOML file, is read into the typed model by
  its `parse_<type>` in `domain/parse.py`, and nothing past the parsers handles a raw dict. A new file shape gets a
  parser there, under the key policy its module docstring states.
- **Exit codes:** `0` ok, `1` a check found problems, `2` usage error, `3` refused for safety.
- **Output.** Reports go to stdout. Diagnostics go to stderr through `logging`, never `print`.

## Anti-patterns

Beside the runtime and layer rules above:

- Printing a score as final while matchers disagree on any of its verdicts.
- A matcher session that can read anything but its prompt, its bundle and its item's checkout: one run from the
  checkout, or with any tool beyond Read, Grep and Glob, or a keys root a matcher's paths could reach.
- Comparing runs that were not all graded in the same round, or pooling runs of different arms on one side.
- Showing a person what any matcher graded on a calibration's grades, counts included, before they have called every
  one: from the `bench match draw` that makes it or a command that reads it, by running any command on its round but
  `bench match agree`, or by quoting its files or a check run on a copy of them, where the person can see it.
- Resuming a run on a host whose served facts differ from its manifest.
- A run with no budget, or a full run on a new model or provider with no 2-item pilot first.
- Copying anything from the live OpenCode store except the one credential row.
- Leaving that credential row, or a host's setup token, behind after `bench host down`.
- Giving a host's setup token to any process but its server, or writing it to a config, a record or an event.
- Any write to the live OpenCode service, its store or its config, or to a field repo.
- Tuning a prompt on a set, then scoring it on that same set as evidence.

## Tests

- **Behaviour.** Tests specify behaviour. Assert exit codes, reports and the files written, never helper calls or
  internals. Never weaken a test to match broken code.
- **Isolation from the outside.** No test touches the network, a model, or the live OpenCode service or its store.
  Fixtures are synthetic. `conftest.py` puts a `claude` that refuses to run first on every test's `PATH`, and a test
  that grades, or runs a host on the Claude subscription, puts `tests/fake_claude.py` before it.
- **Config.** A test that reads config points `XDG_CONFIG_HOME` at its own temporary directory, so it never reads the
  maintainer's config. A test of `bench host` uses the `machine` fixture, which points every XDG home there too: a
  default the test's config leaves out would otherwise name the live OpenCode store. It also puts `tests/fake_bun.py`
  first on `PATH`, since a real `bun` would reach the network for the CLI and an omh commit's dependencies, and names a
  synthetic omh clone as `[host] omh_repo`.
- **Isolation between tests.** Each test stands alone: no shared mutable state, no ordering between tests.
- **Shared helpers.** Fixtures live in `tests/conftest.py`, and the helpers they share with test modules in
  `tests/support.py`, which a test imports by name.
- **Seeds.** A test builds its set and runs as a `Kit` in a staging directory and seeds them into the data root with
  `support.py`'s `seed_set` and `seed_run`, through the store's own writers: a seeded run records what `bench run`
  records, and its grades what `bench match apply` writes.
- **Suppressions.** Silence a ruff or pyrefly finding only on its own line, naming the rule (`# noqa: <code>`,
  `# pyrefly: ignore[<code>]`), with the reason in the same comment.

## Commits

- No commit or PR body carries an agent's attribution: no model co-author, no session line, no "generated with"
  footer.
- A human co-author gets a `Co-Authored-By` line of their own.
- One issue is one PR.

## Validation

Install the hooks once per clone with `uv run pre-commit install`. Before you push, run:

```sh
uv run pytest
uv run ruff check
uv run ruff format --check
uv run pyrefly check
```

To run every hook over the whole tree, field-guard included, use `uv run pre-commit run --all-files`.

CI (`.github/workflows/ci.yml`) runs the same hooks on every pull request and every push to `main`, except field-guard,
which needs your config. The guard runs only on your machine, so never commit with `--no-verify`.
