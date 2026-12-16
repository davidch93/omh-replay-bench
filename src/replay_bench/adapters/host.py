"""A scratch OpenCode host: its home under the hosts root, and `up`, `served`, `interrupt` and `down`.

A host home holds `config/ data/ state/ cache/ tmp/ bin/ work/` (the host's own XDG homes, `TMPDIR`, `PATH` and the
runner's checkouts), with `host.json` (its record), `password`, `serve.log`, and under `omh/dist` its copy of a bundle.
A host on the maintainer's Claude subscription holds `claude-token` too, the setup token its server signs in with.
Its processes run with `HOME` at the home and every XDG home inside it, so nothing they write reaches the live
OpenCode's store, config or service, nor the maintainer's own dotfiles. The CLI is staged by bun once per version under
the hosts root's `.cli/`, never taken from the maintainer's own install, so an upgrade cannot change a host. An omh
commit is staged once under its `.omh/`: the commit's tree, archived from the maintainer's clone, with its locked
dependencies installed by bun. Every host on the commit loads that one tree, so each builds the same config, and a run
resumed on another of them rests on the same facts. An arm with no OMH loads no plugin.

`host.json` is rewritten after each step that changes what the home holds, so `down` can clean up after any of them,
and `up` cleans up a step that failed with `down` itself.
"""

import base64
import dataclasses
import hashlib
import json
import os
import secrets
import shutil
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from replay_bench.adapters import claude, credential, git, proc
from replay_bench.domain import host as rules
from replay_bench.domain.model import (
    Arm,
    HostBundle,
    HostCredential,
    HostRecord,
    HostServer,
    HostSession,
    JsonValue,
    OmhBundle,
    OmhCommit,
    Served,
)
from replay_bench.domain.parse import (
    SCHEMA_VERSION,
    FormatError,
    parse_host_record,
    parse_listed_models,
    parse_served,
    parse_sessions,
)

RECORD_FILE = "host.json"
PASSWORD_FILE = "password"
TOKEN_FILE = "claude-token"
LOG_FILE = "serve.log"
CLI_CACHE = ".cli"
"""Under the hosts root: one staged OpenCode CLI per version, beside bun's package cache, `.bun`. A host's name never
starts with a dot."""
OMH_CACHE = ".omh"
"""Under the hosts root: one staged omh tree per commit, named by the commit, beside bun's package cache, `.bun`."""
DIRECTORIES = ("config", "data", "state", "cache", "tmp", "bin", "work")
SYSTEM_PATH = ("/usr/bin", "/bin")
"""After the host's own `bin/` on its `PATH`: the base utilities a role's shell reads with."""

BUN_TIMEOUT_S = 600.0
"""A cold install of a CLI or of omh's dependencies; a warm one, from bun's cache, takes seconds."""
VERSION_TIMEOUT_S = 60.0
LISTEN_TIMEOUT_S = 60.0
"""From start to the listening line: a cold host takes a few seconds."""
LOAD_TIMEOUT_S = 120.0
"""From the first request in a directory to its plugins loaded and its models listed: the host loads a directory lazily,
and a provider may list its models only once it has asked another program for them."""
STOP_GRACE_S = 10.0
HTTP_TIMEOUT_S = 10.0
SESSION_LIMIT = 200
"""The sessions one answer may list, newest first: far more than one directory holds."""
POLL_S = 0.1

SERVE_ARGS = ("serve", "--hostname", "127.0.0.1", "--port", "0")
"""A server on a port the system picks, so it never takes the live service's fixed one, and on the loopback address,
so a server holding a live key answers this machine alone. 2.5.1 listens there by default, but a host's CLI version
moves with its arm."""

type ServerEnd = Literal["stopped", "killed", "not running", "not this host's"]


class HostError(Exception):
    """A step of `up`, `served` or `down` that failed. The message names the step and what to do."""


class HostExists(HostError):
    """A host by that name already has a home: `up` builds nothing in it."""


@dataclass(frozen=True, slots=True)
class Home:
    """A host's home directory, and where each of its files sits in it."""

    path: Path

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def record(self) -> Path:
        return self.path / RECORD_FILE

    @property
    def password(self) -> Path:
        return self.path / PASSWORD_FILE

    @property
    def token(self) -> Path:
        """The setup token of a host on the maintainer's Claude subscription, while it is up."""
        return self.path / TOKEN_FILE

    @property
    def log(self) -> Path:
        return self.path / LOG_FILE

    @property
    def bin(self) -> Path:
        return self.path / "bin"

    @property
    def binary(self) -> Path:
        return self.bin / rules.HOST_BINARY

    @property
    def config(self) -> Path:
        return self.path / "config" / "opencode" / "opencode.jsonc"

    @property
    def store(self) -> Path:
        return self.path / "data" / "opencode" / "opencode.db"

    @property
    def bundle(self) -> Path:
        return self.path / "omh" / "dist"

    @property
    def check_directory(self) -> Path:
        """The directory `served` asks the host about: OMH and the agents load per directory."""
        return self.path / "work" / ".check"

    def env(self, extra: Mapping[str, str]) -> dict[str, str]:
        """The environment every host process runs in: `extra`, from the config, then the host's own homes."""
        return {
            **extra,
            "HOME": str(self.path),
            "PATH": ":".join([str(self.bin), *SYSTEM_PATH]),
            "TMPDIR": f"{self.path / 'tmp'}/",
            claude.TMP_VARIABLE: str(self.path / "tmp"),
            "LANG": "en_US.UTF-8",
            "XDG_CONFIG_HOME": str(self.path / "config"),
            "XDG_DATA_HOME": str(self.path / "data"),
            "XDG_STATE_HOME": str(self.path / "state"),
            "XDG_CACHE_HOME": str(self.path / "cache"),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class Build:
    """Everything `up` builds a host from, read and checked by the caller."""

    arm: Arm
    arm_path: Path
    arm_sha256: str
    base: Mapping[str, JsonValue]
    base_sha256: str
    integration: str
    """The provider whose one credential row the host takes."""
    claude_token: Path | None
    """The file that holds the setup token a host on `rules.CLAUDE_AGENT` signs in with; any other host needs none."""
    omh_repo: Path | None
    """The local omh clone a commit arm's tree is archived from; an arm on a bundle or on no OMH needs none."""
    live_store: Path
    tools: tuple[str, ...]
    search_path: str
    """The maintainer's `PATH`: where `tools`, `bun` and `claude` are found."""
    env: Mapping[str, str]


@dataclass(frozen=True, slots=True, kw_only=True)
class Down:
    """What `down` did: how the server ended, how many credential rows it deleted, and the files of its home that still
    held a removed key or the setup token, which must be none. With `purged` those files went with the home."""

    server: ServerEnd | None
    """None when the record names no server."""
    deleted: int
    leftovers: tuple[str, ...]
    purged: bool


def home(hosts_root: Path, name: str) -> Home:
    return Home(hosts_root / name)


def names(hosts_root: Path) -> list[str]:
    """The hosts under `hosts_root`, by name: each directory that holds a record."""
    if not hosts_root.is_dir():
        return []
    return sorted(entry.name for entry in hosts_root.iterdir() if (entry / RECORD_FILE).is_file())


def read(home: Home) -> HostRecord:
    """The host's record.

    Raises:
        FormatError: the record is missing or does not parse.
    """
    try:
        text = home.record.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise FormatError(home.record, "", "is missing: no host by that name") from error
    except (OSError, UnicodeDecodeError) as error:
        raise FormatError(home.record, "", f"cannot read: {error}") from error
    try:
        return parse_host_record(json.loads(text), home.record)
    except json.JSONDecodeError as error:
        raise FormatError(home.record, "", f"not valid JSON: {error}") from error


def up(home: Home, build: Build, *, cli_root: Path, omh_root: Path) -> HostRecord:
    """Build the host, take its credential row, start its server and wait until that lists the arm's model. A step that
    fails is cleaned up by `down`, which stops what was started and proves the credential row gone.

    Raises:
        HostExists: a host by that name has a home already.
        HostError: a step failed; the home is left, holding no credential and running nothing, for its log.
        credential.CredentialError: the live store holds no single row to take, before anything is built.
    """
    if home.path.exists():
        raise HostExists(
            f"host {home.name} exists at {home.path}: bench host down {home.name} --purge, or --name another"
        )
    login = _claude_login(build)
    row = credential.find(build.live_store, build.integration, "key" if login is None else "external")
    tools = _resolve_tools(build.tools, build.search_path)
    if login is not None:
        tools[claude.PROGRAM] = login.program
    bun = _resolve_bun(build.search_path)
    source = _omh_source(build)
    config = config_of(home, build.arm, build.base, omh_root)
    record = HostRecord(
        arm=str(build.arm_path),
        arm_sha256=build.arm_sha256,
        opencode=build.arm.opencode,
        omh=source.omh,
        base_sha256=build.base_sha256,
        config_sha256=hashlib.sha256(config).hexdigest(),
    )
    for directory in DIRECTORIES:
        (home.path / directory).mkdir(parents=True)
    _write_record(home, record)
    try:
        _stage_omh(home, source, omh_root, bun)
        home.config.parent.mkdir(parents=True, exist_ok=True)
        home.config.write_bytes(config)
        _link(home, _stage_cli(cli_root, build.arm.opencode, bun), tools)
        # A server started without a password picks its own, which no client of this tool could then send.
        _write_private(home.password, secrets.token_urlsafe(32))
        record = _first_boot(home, build, record)
        credential.copy(row, home.store)
        if login is not None:
            _write_private(home.token, login.token)
        record = _write_record(
            home, dataclasses.replace(record, credential=HostCredential(integration=build.integration, id=row.id))
        )
        server = _serve(home, build.env)
        record = _write_record(home, dataclasses.replace(record, server=server))
        if build.arm.model is not None:
            _await_model(home, server, build.arm.model)
        return record
    except BaseException as error:
        _abandon(home, build.live_store, error)
        raise


def config_of(home: Home, arm: Arm, base: Mapping[str, JsonValue], omh_root: Path) -> bytes:
    """The `opencode.jsonc` `up` writes into `home` for `arm` on `base`, with omh commits staged under `omh_root`,
    byte for byte: what `check` hashes to tell whether the host was built from the arm and the config base as they are
    now."""
    return _render(rules.host_config(arm, base, plugin_dir(home, arm, omh_root)))


def plugin_dir(home: Home, arm: Arm, omh_root: Path) -> Path | None:
    """Where the host at `home` loads `arm`'s OMH from, with omh commits staged under `omh_root`."""
    found = rules.plugin_dir(arm, trees=omh_root, bundle=home.bundle)
    return None if found is None else Path(found)


def served(home: Home, record: HostRecord, env: Mapping[str, str]) -> Served:
    """What the host serves: its CLI's version and its Claude Code's, its plugins once OMH has loaded, and its agents.

    Raises:
        HostError: the host is not up, did not answer, or no longer has the Claude Code it came up with.
    """
    if record.server is None or not _is_this_hosts_server(home, record.server.pid):
        raise HostError(f"host {home.name} is not up: bench host down {home.name} --purge, then bench host up")
    opencode, claude_code = _cli_version(home, env), _claude_version(home, record, env)
    home.check_directory.mkdir(parents=True, exist_ok=True)
    password = home.password.read_text(encoding="utf-8").strip()
    deadline = time.monotonic() + LOAD_TIMEOUT_S
    while True:
        plugins = _get(record.server.url, password, "/api/plugin", home.check_directory)
        agents = _get(record.server.url, password, "/api/agent", home.check_directory)
        try:
            reading = parse_served(opencode, plugins, agents, home.record)
        except FormatError as error:
            raise HostError(f"host {home.name} answered in a shape this tool does not read: {error}") from error
        if rules.loaded(reading) or time.monotonic() >= deadline:
            return dataclasses.replace(reading, claude=claude_code)
        time.sleep(POLL_S)


def secret(home: Home, held: HostCredential) -> str | None:
    """What the host signs in to its provider with, which nothing a run keeps may hold: its setup token, or the API key
    of the row it took.

    Raises:
        OSError: the host's setup token cannot be read.
        credential.CredentialError: its store cannot be read.
    """
    if held.integration == rules.CLAUDE_AGENT:
        return home.token.read_text(encoding="utf-8").strip()
    return credential.key_of(home.store, held.id) or None


def sessions(home: Home, record: HostRecord, directory: Path) -> tuple[HostSession, ...]:
    """Every session opened in `directory` on the host's server: an agent's, and those of its subagents.

    Raises:
        HostError: the host is not up, did not answer, or answered in a shape this tool does not read.
    """
    if record.server is None:
        raise HostError(f"host {home.name} is not up: no server to ask for its sessions")
    password = home.password.read_text(encoding="utf-8").strip()
    route = f"/api/session?{urllib.parse.urlencode({'directory': str(directory), 'limit': SESSION_LIMIT})}"
    try:
        return parse_sessions(_get(record.server.url, password, route, directory), home.record)
    except FormatError as error:
        raise HostError(f"host {home.name} answered in a shape this tool does not read: {error}") from error


def interrupt(home: Home, record: HostRecord, session: str, directory: Path) -> bool:
    """Stop the agent of session `session`, opened in `directory`, if it is running on the host's server: killing a
    client of the server leaves its session running there. Returns whether one was running.

    Raises:
        HostError: the host is not up, or did not answer.
    """
    if record.server is None:
        raise HostError(f"host {home.name} is not up: no server to interrupt session {session} on")
    password = home.password.read_text(encoding="utf-8").strip()
    route = f"/api/session/{urllib.parse.quote(session, safe='')}/interrupt"
    answer = _request(record.server.url, password, route, directory, method="POST")
    return isinstance(answer, dict) and answer.get("interrupted") is True


def down(home: Home, record: HostRecord, *, live_store: Path, purge: bool = False) -> Down:
    """Stop the host's server, delete its credential rows, vacuum its store and check that no file of its home still
    holds a removed key or the setup token; then remove the password and the token's own file, and with `purge` the
    whole home. A home that is down already goes through the same checks. A key still found is reported, and `purge`
    removes it with the home: a copy outside the credential rows, such as one a role printed, is one no later `down`
    could reach.

    The server is stopped only when its recorded process runs this host's CLI: a process id the system has since
    given to another process is left running, and reported.

    Raises:
        HostError: the store could not be cleaned, as when something still holds it open.
    """
    server: ServerEnd | None = None
    if record.server is not None:
        server = _stop(home, record.server.pid)
        record = _write_record(home, dataclasses.replace(record, server=None))
    try:
        deleted = credential.delete(home.store)
        keys = [row.key for row in deleted]
        if not deleted and record.credential is not None:
            # The rows went in an earlier down that stopped short of its proof: search for the live row's key.
            keys.append(credential.key_of(live_store, record.credential.id))
        if (token := _token(home)) is not None:
            keys.append(token)
        credential.vacuum(home.store)
        left = tuple(name for name in credential.leftovers(home.path, keys) if name != TOKEN_FILE)
    except credential.CredentialError as error:
        raise HostError(f"host {home.name}: {error}") from error
    purged = purge and server != "not this host's"
    if purged:
        shutil.rmtree(home.path)
    elif not left:
        for private in (home.password, home.token):
            private.unlink(missing_ok=True)
        _write_record(home, dataclasses.replace(record, credential=None))
    return Down(server=server, deleted=len(deleted), leftovers=left, purged=purged)


def state(home: Home, record: HostRecord) -> Literal["up", "down", "stopped"]:
    """`up` with its server running, `down` with none recorded, `stopped` when the recorded one no longer runs."""
    if record.server is None:
        return "down"
    return "up" if _is_this_hosts_server(home, record.server.pid) else "stopped"


def tree_hash(directory: Path) -> str:
    """The sha256 over every file below `directory`: each file's own sha256 beside its path, in path order."""
    digest = hashlib.sha256()
    files = sorted((path.relative_to(directory).as_posix(), path) for path in directory.rglob("*") if path.is_file())
    for relative, path in files:
        with path.open("rb") as file:
            digest.update(f"{hashlib.file_digest(file, 'sha256').hexdigest()}  {relative}\n".encode())
    return digest.hexdigest()


@dataclass(frozen=True, slots=True, kw_only=True)
class _OmhSource:
    """What a host's OMH is staged from, checked before anything is built, and how its record names it."""

    omh: OmhCommit | HostBundle | None
    path: Path | None = None
    """The omh clone a commit is archived from, or the arm's bundle."""


def _omh_source(build: Build) -> _OmhSource:
    match build.arm.omh:
        case None:
            return _OmhSource(omh=None)
        case OmhCommit(commit=commit) as omh:
            if build.omh_repo is None:
                raise HostError("an arm on an omh commit needs the config's [host] omh_repo: a local clone of omh")
            try:
                held = git.has_commit(build.omh_repo, commit)
            except git.NotARepository as error:
                raise HostError(f"[host] omh_repo: {error}") from error
            if not held:
                raise HostError(f"the omh clone at {build.omh_repo} holds no commit {commit}: fetch it there first")
            return _OmhSource(omh=omh, path=build.omh_repo)
        case OmhBundle(dist=dist):
            source = Path(dist)
            if not (source / "index.js").is_file():
                raise HostError(f"the arm's bundle {source} holds no index.js: build it first")
            return _OmhSource(omh=HostBundle(source=str(source), tree_hash=tree_hash(source)), path=source)


def _stage_omh(home: Home, source: _OmhSource, omh_root: Path, bun: Path) -> None:
    match source:
        case _OmhSource(omh=OmhCommit(commit=commit), path=Path() as repo):
            _stage_commit(omh_root, repo, commit, bun)
        case _OmhSource(omh=HostBundle(tree_hash=staged), path=Path() as dist):
            home.bundle.parent.mkdir()
            shutil.copytree(dist, home.bundle, symlinks=True)
            if (copied := tree_hash(home.bundle)) != staged:
                raise HostError(f"the bundle {dist} changed while it was copied ({staged[:12]}, then {copied[:12]})")
        case _:
            pass


def _stage_commit(omh_root: Path, repo: Path, commit: str, bun: Path) -> None:
    """The tree of `commit`, archived from `repo` into `omh_root` the first time a host asks for it, then its locked
    dependencies installed by bun with lifecycle scripts off. The tree is the commit's, whatever the clone's work tree
    holds; it moves into place whole, and bun links only within it."""
    staged = omh_root / commit
    if staged.is_dir():
        return
    omh_root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{commit}.", dir=omh_root))
    archive = staging.with_name(f"{staging.name}.tar")
    try:
        try:
            git.archive(repo, commit, archive)
        except git.GitError as error:
            raise HostError(str(error)) from error
        with tarfile.open(archive) as tar:
            tar.extractall(staging, filter="data")
        if not (staging / rules.OMH_PLUGIN / "package.json").is_file():
            raise HostError(f"omh commit {commit[:12]} holds no {rules.OMH_PLUGIN}/package.json: not one of omh v0")
        _bun(bun, ["install", "--frozen-lockfile"], cwd=staging, step=f"bun install in omh commit {commit[:12]}")
        _place(staging, staged)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    finally:
        archive.unlink(missing_ok=True)


def _place(staging: Path, staged: Path) -> None:
    """Move a tree built in `staging` into place at `staged`, whole. Where another host's `up` placed one there first,
    from the same commit or CLI version, that one stays, and `staging` is removed."""
    try:
        staging.rename(staged)
    except OSError:
        if not staged.is_dir():
            raise
        shutil.rmtree(staging, ignore_errors=True)


def _stage_cli(cli_root: Path, version: str, bun: Path) -> Path:
    """The CLI binary for `version`, installed by bun into `cli_root` the first time a host asks for it."""
    staged = cli_root / version
    package = f"@opencode/cli@{version}"
    if not staged.is_dir():
        cli_root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{version}.", dir=cli_root))
        try:
            (staging / "package.json").write_text('{"private": true}\n', encoding="utf-8")
            _bun(bun, ["add", "--exact", package], cwd=staging, step=f"bun add {package}")
            _place(staging, staged)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
    binaries = sorted(staged.glob("node_modules/@opencode/cli-*/bin/opencode"))
    if len(binaries) != 1:
        raise HostError(f"{staged}: {len(binaries)} platform binaries of {package}, not one")
    return binaries[0]


def _bun(bun: Path, command: Sequence[str], *, cwd: Path, step: str) -> None:
    """Run an installing `command` of bun's in the staging directory `cwd`, with lifecycle scripts off; `step` names it
    in a refusal. It runs on a HOME of its own and the cache beside `cwd`: no maintainer npmrc or bunfig, nor any token
    of theirs, reaches it."""
    done = proc.run(
        [str(bun), *command, "--ignore-scripts"],
        timeout_s=BUN_TIMEOUT_S,
        cwd=cwd,
        env={"HOME": str(cwd), "BUN_INSTALL_CACHE_DIR": str(cwd.parent / ".bun")},
    )
    if done.returncode != 0:
        raise HostError(f"{step} exited {done.returncode}: {_tail(done.stderr)}")


def _resolve_bun(search_path: str) -> Path:
    if (bun := shutil.which("bun", path=search_path)) is None:
        raise HostError("bun is not on your PATH: a host's CLI and an omh commit's dependencies are installed with it")
    return Path(bun)


def _resolve_tools(tools: tuple[str, ...], search_path: str) -> dict[str, Path]:
    resolved = {tool: shutil.which(tool, path=search_path) for tool in tools}
    if missing := [tool for tool, found in resolved.items() if found is None]:
        raise HostError(f"not found on your PATH: {', '.join(missing)}; fix [host] tools")
    return {tool: Path(found) for tool, found in resolved.items() if found is not None}


@dataclass(frozen=True, slots=True, kw_only=True)
class _ClaudeLogin:
    """What a host on the maintainer's Claude subscription runs its models with."""

    program: Path
    """Claude Code's own file, past the links an update repoints, so the host stays on the version it came up with."""
    token: str = dataclasses.field(repr=False)


def _claude_login(build: Build) -> _ClaudeLogin | None:
    """What the host signs in to Claude with, checked before anything is built; None for any other provider."""
    if build.integration != rules.CLAUDE_AGENT:
        return None
    if build.claude_token is None:
        raise HostError(f"an arm on {rules.CLAUDE_AGENT} needs the config's [host] claude_token: a setup token's file")
    if (program := shutil.which(claude.PROGRAM, path=build.search_path)) is None:
        raise HostError(f"claude is not on your PATH: a host on {rules.CLAUDE_AGENT} runs its models with it")
    return _ClaudeLogin(program=Path(program).resolve(), token=credential.read_token(build.claude_token))


def _token(home: Home) -> str | None:
    try:
        return home.token.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None


def _link(home: Home, binary: Path, tools: Mapping[str, Path]) -> None:
    home.binary.symlink_to(binary)
    for tool, program in tools.items():
        (home.bin / tool).symlink_to(program)
    path = home.env({})["PATH"]
    if reachable := [f"{name} at {found}" for name in rules.OFF_PATH if (found := shutil.which(name, path=path))]:
        raise HostError(f"the host's PATH reaches {', '.join(reachable)}: a host never runs them")


def _write_private(path: Path, text: str) -> None:
    """Write `text` to a new file at `path` that its owner alone can read."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(text + "\n")


def _first_boot(home: Home, build: Build, record: HostRecord) -> HostRecord:
    """Start the server once, so it creates its store with the tables a credential row goes into, and stop it."""
    record = _write_record(home, dataclasses.replace(record, server=_serve(home, build.env)))
    if record.server is not None:
        _stop(home, record.server.pid)
    if not home.store.is_file():
        raise HostError(f"the host's server ran and made no store at {home.store}")
    return _write_record(home, dataclasses.replace(record, server=None))


def _serve(home: Home, extra: Mapping[str, str]) -> HostServer:
    """Start the server on a port the system picks, and return it once it answers an authenticated request. It alone is
    given the host's setup token, where the home holds one: no client of it, nor an item's `uv sync`, runs with it."""
    password = home.password.read_text(encoding="utf-8").strip()
    offset = home.log.stat().st_size if home.log.exists() else 0
    env = home.env(extra) | {"OPENCODE_PASSWORD": password}
    if (token := _token(home)) is not None:
        env[claude.TOKEN_VARIABLE] = token
    pid = proc.start([str(home.binary), *SERVE_ARGS], env=env, cwd=home.path, log=home.log)
    try:
        url = _await_listening(home, pid, offset)
        _await_answer(url, password, home.check_directory)
    except BaseException:
        proc.stop(pid, grace_s=STOP_GRACE_S)
        raise
    return HostServer(url=url, pid=pid)


def _await_listening(home: Home, pid: int, offset: int) -> str:
    deadline = time.monotonic() + LISTEN_TIMEOUT_S
    while True:
        with home.log.open("rb") as log:
            log.seek(offset)
            written = log.read().decode("utf-8", errors="replace")
        if (url := rules.listening_url(written)) is not None:
            return url
        if not proc.running(pid):
            raise HostError(f"the host's server exited before it listened: {_tail(written)}")
        if time.monotonic() >= deadline:
            raise HostError(f"the host's server did not listen within {LISTEN_TIMEOUT_S:g}s: see {home.log}")
        time.sleep(POLL_S)


def _await_answer(url: str, password: str, directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + LISTEN_TIMEOUT_S
    while True:
        try:
            _get(url, password, "/api/plugin", directory)
            return
        except HostError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(POLL_S)


def _await_model(home: Home, server: HostServer, model: str) -> None:
    """Wait until the server lists the pin `model`: it answers before its providers have listed theirs, and a run
    started by then finds its model unavailable."""
    password = home.password.read_text(encoding="utf-8").strip()
    deadline = time.monotonic() + LOAD_TIMEOUT_S
    while True:
        answer = _get(server.url, password, "/api/model", home.check_directory)
        try:
            reason = rules.unlisted(model, parse_listed_models(answer, home.record))
        except FormatError as error:
            raise HostError(f"host {home.name} answered in a shape this tool does not read: {error}") from error
        if reason is None:
            return
        if time.monotonic() >= deadline:
            raise HostError(f"after {LOAD_TIMEOUT_S:g}s the host's server {reason}")
        time.sleep(POLL_S)


def _stop(home: Home, pid: int) -> ServerEnd:
    if not proc.running(pid):
        return "not running"
    if not _is_this_hosts_server(home, pid):
        return "not this host's"
    return "killed" if proc.stop(pid, grace_s=STOP_GRACE_S) else "stopped"


def _is_this_hosts_server(home: Home, pid: int) -> bool:
    """Whether process `pid` is this host's server: its command line is the one `_serve` started, by the path of this
    home's own CLI link. A process id the system gave to another process since then fails it."""
    command = proc.command_line(pid)
    return command is not None and f"{home.binary} {' '.join(SERVE_ARGS)}" in command


def _cli_version(home: Home, env: Mapping[str, str]) -> str:
    done = proc.run([str(home.binary), "--version"], timeout_s=VERSION_TIMEOUT_S, env=home.env(env), cwd=home.path)
    version = rules.cli_version(done.stdout) if done.returncode == 0 else None
    if version is None:
        raise HostError(f"{home.binary} --version exited {done.returncode}: {_tail(done.stdout + done.stderr)}")
    return version


def _claude_version(home: Home, record: HostRecord, env: Mapping[str, str]) -> str | None:
    """The version of the Claude Code the host runs its models with, None on any other provider."""
    if record.credential is None or record.credential.integration != rules.CLAUDE_AGENT:
        return None
    try:
        return claude.version(home.env(env))
    except (claude.ClaudeError, proc.ProcError) as error:
        raise HostError(
            f"host {home.name} cannot run the Claude Code it came up with, which an update may have removed: bench "
            f"host down {home.name} --purge, then bench host up: {error}"
        ) from error


def _get(url: str, password: str, route: str, directory: Path) -> object:
    return _request(url, password, route, directory, method="GET")


def _request(url: str, password: str, route: str, directory: Path, *, method: str) -> object:
    """The JSON body of an authenticated request of `route`, about `directory`. No proxy is used: the maintainer's
    proxy variables would send a request for the host's local port to the proxy."""
    token = base64.b64encode(f"opencode:{password}".encode()).decode()
    request = urllib.request.Request(
        url + route,
        headers={"Authorization": f"Basic {token}", "x-opencode-directory": str(directory)},
        method=method,
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=HTTP_TIMEOUT_S) as response:
            return json.loads(response.read())
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise HostError(f"{method} {url}{route}: {error}") from error


def _abandon(home: Home, live_store: Path, cause: BaseException) -> None:
    """Undo a failed `up` with `down`, so the failure leaves no server running and no credential row in the store."""
    try:
        cleaned = down(home, read(home), live_store=live_store)
    except (HostError, FormatError) as error:
        raise HostError(f"host {home.name}: after {cause!r}, cleaning up failed too: {error}") from cause
    if cleaned.leftovers:
        raise HostError(
            f"host {home.name}: after {cause!r}, its credential key is still in {', '.join(cleaned.leftovers)}"
        ) from cause


def _write_record(home: Home, record: HostRecord) -> HostRecord:
    """Write `record` whole: a reader sees the record before or after, never a part of it."""
    staging = home.record.with_name(f".{RECORD_FILE}.tmp")
    staging.write_bytes(_render(_record_json(record)))
    staging.replace(home.record)
    return record


def _record_json(record: HostRecord) -> dict[str, JsonValue]:
    value: dict[str, JsonValue] = {
        "schema_version": SCHEMA_VERSION,
        "arm": record.arm,
        "arm_sha256": record.arm_sha256,
        "opencode": record.opencode,
        "omh": rules.omh_json(record.omh),
        "base_sha256": record.base_sha256,
        "config_sha256": record.config_sha256,
    }
    if record.credential is not None:
        value["credential"] = {"integration": record.credential.integration, "id": record.credential.id}
    if record.server is not None:
        value["server"] = {"url": record.server.url, "pid": record.server.pid}
    return value


def _render(value: Mapping[str, JsonValue]) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode()


def _tail(text: str, lines: int = 5) -> str:
    return " | ".join(text.strip().splitlines()[-lines:]) or "(no output)"
