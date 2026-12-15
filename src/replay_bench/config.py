"""The tool's one reader of its environment, its config file and its arm files; every other module receives typed
values from here.

The config lives at `$XDG_CONFIG_HOME/omh-replay-bench/config.toml` (by default under `~/.config`), never in the repo,
because it names the maintainer's field repos and hosts. `config.example.toml` documents every key read here, and
`arms/example.toml` every key of an arm.
"""

import dataclasses
import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from replay_bench.domain.host import HOST_BINARY, OFF_PATH
from replay_bench.domain.model import Arm, OmhBundle, Price
from replay_bench.domain.parse import FormatError, parse_arm

CONFIG_FILE = Path("omh-replay-bench") / "config.toml"
DATA_ROOT = Path("omh-field-corpora") / "replay-bench"  # field-guard: allow the default data root's place
"""The default data root, under the XDG data home: beside the field corpora, which never enter the repo."""
CORPORA = DATA_ROOT.parts[0]
"""The corpora directory's name, which a host's paths must never carry: the runner's leak audit looks for it."""
HOSTS_ROOT = Path("omh-replay-bench") / "hosts"
"""The default hosts root, under the XDG state home: away from the data root, for the same reason."""
KEYS_ROOT = Path("omh-replay-bench") / "keys"
"""The default keys root, under the XDG state home, where rounds' blinding assignments are kept."""
MATCH_ROOT = Path("omh-replay-bench") / "match"
"""The default match root, under the XDG state home: a headless matcher's working directory and its checkouts."""
CLAUDE_LOGIN = ("HOME", "USER")
"""What a headless `claude` needs to find the maintainer's Claude Code login: without `USER` it finds none."""

DEFAULT_TOOLS = ("git", "rg", "uv", "python3")
"""What a host's `bin/` links by default: git for checkouts and the role's reads, rg for the host's own search tools
(without it the host downloads one), uv and python3 for the items' tests."""
REFUSED_TOOLS = (*OFF_PATH, HOST_BINARY)
"""Never linked into a host as a tool: the programs `domain.host.OFF_PATH` keeps off its `PATH`, and the name its own
CLI is linked under."""
MODEL_ID = re.compile(r"[^/\s#]+/[^\s#]+")
"""A `[prices]` key, matched whole: `provider/model`. A variant moves no price."""
REFUSED_ENV = re.compile(r"HOME|PATH|TMPDIR|LANG|XDG_\w*|OPENCODE_\w*|CLAUDE_CODE_(OAUTH_TOKEN|TMPDIR)")
"""Variables the host sets for itself, which `[host.env]` cannot replace: they are what keeps it off the live homes, and
the setup token, which belongs in `claude_token`'s file and never in the config."""


class ConfigError(Exception):
    """The config file exists but cannot be used. The message names the file and the offending key."""


@dataclass(frozen=True, slots=True)
class HostConfig:
    """`[host]`: what every scratch host on this machine is built from. A key the file leaves out takes its default
    from `defaults`."""

    live_store: Path
    """`store`: the live OpenCode store, read only for the one credential row a host takes."""
    search_path: str
    """The maintainer's `PATH`, which the host's tools are looked up on. Never the host's own `PATH`."""
    base: Path | None = None
    """`base`: the JSON file every host's `opencode.jsonc` is built on. `bench host up` and `check` refuse to run
    without one."""
    credential: str | None = None
    """`credential`: the provider whose API key a host takes when its arm pins no model."""
    claude_token: Path | None = None
    """`claude_token`: the file that holds the setup token a host on the maintainer's Claude subscription signs in with.
    Only its path is config."""
    omh_repo: Path | None = None
    """`omh_repo`: a local clone of omh, which a commit arm's tree is archived from. Read only: its work tree, its
    branch and anything uncommitted never reach a host."""
    tools: tuple[str, ...] = DEFAULT_TOOLS
    """`tools`: the programs on `search_path` each host's `bin/` links."""
    env: Mapping[str, str] = dataclasses.field(default_factory=dict)
    """`[host.env]`: variables the host's processes get besides their own, such as a shared uv cache."""


@dataclass(frozen=True, slots=True)
class Config:
    """The config's typed values. A key the file leaves out takes its default from `defaults`."""

    data_root: Path
    """`[roots] data`: where sets, suites, runs and rounds live."""
    hosts_root: Path
    """`[roots] hosts`: where scratch hosts' homes live."""
    keys_root: Path
    """`[roots] keys`: where rounds' blinding assignments live."""
    match_root: Path
    """`[roots] match`: where a headless matcher runs, and the checkouts every matcher reads."""
    host: HostConfig
    guard_patterns: tuple[re.Pattern[str], ...] = ()
    """`[guard] patterns`, compiled case-insensitively: the internal names `bench guard` refuses."""
    field_roots: tuple[Path, ...] = ()
    """`[fields] roots`: the directories the field repos are checked out under. A brief's path into a field checkout
    is pointed at the replay checkout, and a tool call that names one is a leak."""
    prices: Mapping[str, Price] = dataclasses.field(default_factory=dict)
    """`[prices]`: each model's list price, by `provider/model`. A run's spend and its budget are reckoned in them."""
    booked_zero: frozenset[str] = frozenset()
    """`[providers] booked_zero`: providers that book every call at $0 on an allowance plan, so a step booked above
    $0 means the allowance is spent and every further step is billed."""
    claude_env: Mapping[str, str] = dataclasses.field(default_factory=dict)
    """The variables of `CLAUDE_LOGIN` the maintainer's shell sets, which a headless matcher's `claude` is given."""
    temp_dirs: tuple[Path, ...] = ()
    """This machine's temp directory, as `TMPDIR` names it (`/tmp` without one) and resolved. Not a key: the field's
    host ran on this machine as this user, so a brief's OpenCode worktree under it is the item's tree, recorded by its
    resolved path (`/private/var/…` on macOS)."""


def config_path(env: Mapping[str, str] = os.environ) -> Path:
    """Where the config is read from. A relative `XDG_CONFIG_HOME` is ignored, as the XDG spec requires."""
    return _xdg_home(env, "XDG_CONFIG_HOME", Path(".config")) / CONFIG_FILE


def defaults(env: Mapping[str, str] = os.environ) -> Config:
    """What a missing config means to the commands that run without one: every key at its default."""
    data_home = _xdg_home(env, "XDG_DATA_HOME", Path(".local", "share"))
    state_home = _xdg_home(env, "XDG_STATE_HOME", Path(".local", "state"))
    return Config(
        data_root=data_home / DATA_ROOT,
        hosts_root=state_home / HOSTS_ROOT,
        keys_root=state_home / KEYS_ROOT,
        match_root=state_home / MATCH_ROOT,
        claude_env={name: env[name] for name in CLAUDE_LOGIN if env.get(name)},
        temp_dirs=_temp_dirs(env),
        host=HostConfig(
            live_store=data_home / "opencode" / "opencode.db",
            search_path=_search_path(env),
        ),
    )


def load(path: Path, env: Mapping[str, str] = os.environ) -> Config | None:
    """Read the config at `path`, or return None when no file is there; each caller decides what a missing one means.
    A key the file leaves out takes its default from `env`, as `defaults` gives it.

    Raises:
        ConfigError: the file cannot be read, is not TOML, holds an unknown key, or holds a value of the wrong shape.
            Unknown keys are refused so a misspelt `[guard]` cannot silently drop every pattern.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as error:
        raise ConfigError(f"{path}: cannot read: {error.strerror or error}") from error
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: not valid TOML: {error}") from error
    _refuse_unknown(data, {"guard", "roots", "host", "fields", "prices", "providers"}, "", path)
    guard = _table(data, "guard", {"patterns"}, path)
    patterns = guard.get("patterns", [])
    if not isinstance(patterns, list) or not all(isinstance(source, str) for source in patterns):
        raise ConfigError(f"{path}: guard.patterns must be a list of strings")
    default = defaults(env)
    roots = _table(data, "roots", {"data", "hosts", "keys", "match"}, path)
    return Config(
        data_root=_root(roots["data"], "roots.data", path) if "data" in roots else default.data_root,
        hosts_root=_root(roots["hosts"], "roots.hosts", path) if "hosts" in roots else default.hosts_root,
        keys_root=_root(roots["keys"], "roots.keys", path) if "keys" in roots else default.keys_root,
        match_root=_root(roots["match"], "roots.match", path) if "match" in roots else default.match_root,
        claude_env=default.claude_env,
        temp_dirs=default.temp_dirs,
        host=_host(_table(data, "host", HOST_KEYS, path), default.host, path),
        guard_patterns=tuple(_compile_guard_pattern(source, path) for source in patterns),
        field_roots=_field_roots(_table(data, "fields", {"roots"}, path), path),
        prices=_prices(data.get("prices", {}), path),
        booked_zero=_booked_zero(_table(data, "providers", {"booked_zero"}, path), path),
    )


def load_arm(path: Path) -> Arm:
    """Read the arm file at `path`. A relative `bundle` path is read from the arm file's directory, and `~` is expanded.

    Raises:
        ConfigError: the file cannot be read, is not UTF-8 TOML, or does not fit an arm's shape. The message names
            the key.
    """
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigError(f"{path}: cannot read: {error.strerror or error}") from error
    except UnicodeDecodeError as error:
        raise ConfigError(f"{path}: not UTF-8: {error.reason} at byte {error.start}") from error
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: not valid TOML: {error}") from error
    try:
        arm = parse_arm(data, path)
    except FormatError as error:
        raise ConfigError(str(error)) from error
    if isinstance(arm.omh, OmhBundle):
        dist = Path(arm.omh.dist).expanduser()
        if not dist.is_absolute():
            dist = path.absolute().parent / dist
        arm = dataclasses.replace(arm, omh=OmhBundle(dist=dist))
    return arm


HOST_KEYS = {"base", "claude_token", "credential", "omh_repo", "store", "tools", "env"}
PRICE_KEYS = ("input", "output", "cache_read", "cache_write")


def _field_roots(table: dict[str, Any], path: Path) -> tuple[Path, ...]:
    roots = table.get("roots", [])
    if not isinstance(roots, list):
        raise ConfigError(f"{path}: fields.roots must be a list of paths")
    return tuple(_root(root, f"fields.roots[{index}]", path) for index, root in enumerate(roots))


def _prices(table: object, path: Path) -> dict[str, Price]:
    if not isinstance(table, dict):
        raise ConfigError(f"{path}: [prices] must be a table")
    prices: dict[str, Price] = {}
    for model, price in table.items():
        if not MODEL_ID.fullmatch(model):
            raise ConfigError(f"{path}: prices.{model}: name a model as provider/model, without a #variant")
        if not isinstance(price, dict):
            raise ConfigError(f"{path}: prices.{model} must be a table of {', '.join(PRICE_KEYS)}")
        _refuse_unknown(price, set(PRICE_KEYS), f"prices.{model}.", path)
        per_mtok: list[float] = []
        for key in PRICE_KEYS:
            value = price.get(key)
            if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value < float("inf"):
                raise ConfigError(f"{path}: prices.{model}.{key} must be dollars per million tokens, 0 or more")
            per_mtok.append(float(value))
        prices[model] = Price(input=per_mtok[0], output=per_mtok[1], cache_read=per_mtok[2], cache_write=per_mtok[3])
    return prices


def _booked_zero(table: dict[str, Any], path: Path) -> frozenset[str]:
    providers = table.get("booked_zero", [])
    if not isinstance(providers, list) or not all(isinstance(name, str) and name for name in providers):
        raise ConfigError(f"{path}: providers.booked_zero must be a list of provider ids")
    return frozenset(providers)


def _host(table: dict[str, Any], default: HostConfig, path: Path) -> HostConfig:
    tools = table.get("tools", list(default.tools))
    if not isinstance(tools, list) or not all(isinstance(tool, str) and tool for tool in tools):
        raise ConfigError(f"{path}: host.tools must be a list of program names")
    for tool in tools:
        if "/" in tool or tool in REFUSED_TOOLS:
            raise ConfigError(
                f"{path}: host.tools cannot hold {tool!r}: name a program, never {', '.join(REFUSED_TOOLS)}"
            )
    env = table.get("env", {})
    if not isinstance(env, dict) or not all(isinstance(value, str) for value in env.values()):
        raise ConfigError(f"{path}: [host.env] must be a table of strings")
    if refused := sorted(name for name in env if REFUSED_ENV.fullmatch(name)):
        raise ConfigError(f"{path}: [host.env] cannot set {', '.join(refused)}: the host sets it for itself")
    return HostConfig(
        live_store=_root(table["store"], "host.store", path) if "store" in table else default.live_store,
        search_path=default.search_path,
        base=_root(table["base"], "host.base", path) if "base" in table else None,
        credential=_name(table, "credential", path),
        claude_token=_root(table["claude_token"], "host.claude_token", path) if "claude_token" in table else None,
        omh_repo=_root(table["omh_repo"], "host.omh_repo", path) if "omh_repo" in table else None,
        tools=tuple(tools),
        env={name: str(Path(value).expanduser()) if value.startswith("~") else value for name, value in env.items()},
    )


def _search_path(env: Mapping[str, str]) -> str:
    """The maintainer's `PATH`, without the bin directory of the virtual environment this tool runs in: `uv run`
    puts it first, and a host would link this tool's own Python as its `python3`."""
    path = env.get("PATH", os.defpath).split(os.pathsep)
    venv = env.get("VIRTUAL_ENV")
    own = str(Path(venv) / "bin") if venv else None
    return os.pathsep.join(entry for entry in path if entry != own)


def _temp_dirs(env: Mapping[str, str]) -> tuple[Path, ...]:
    given = Path(env.get("TMPDIR") or "/tmp")
    return tuple(dict.fromkeys((given, given.resolve())))


def _name(table: dict[str, Any], key: str, path: Path) -> str | None:
    value = table.get(key)
    if value is not None and (not isinstance(value, str) or not value):
        raise ConfigError(f"{path}: host.{key} must be a non-empty string")
    return value


def _xdg_home(env: Mapping[str, str], variable: str, under_home: Path) -> Path:
    base = env.get(variable, "")
    return Path(base) if base and Path(base).is_absolute() else Path.home() / under_home


def _table(data: dict[str, Any], name: str, known: set[str], path: Path) -> dict[str, Any]:
    table = data.get(name, {})
    if not isinstance(table, dict):
        raise ConfigError(f"{path}: [{name}] must be a table")
    _refuse_unknown(table, known, f"{name}.", path)
    return table


def _root(value: object, key: str, path: Path) -> Path:
    """A root directory as the config names it: `~` is expanded, and a relative path is refused, since it would move
    with the working directory."""
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{path}: {key} must be a path")
    root = Path(value).expanduser()
    if not root.is_absolute():
        raise ConfigError(f"{path}: {key} must be an absolute path or start with ~, not {value!r}")
    return root


def _refuse_unknown(table: dict[str, Any], known: set[str], prefix: str, path: Path) -> None:
    if unknown := sorted(table.keys() - known):
        raise ConfigError(f"{path}: unknown key {', '.join(prefix + key for key in unknown)}")


def _compile_guard_pattern(source: str, path: Path) -> re.Pattern[str]:
    try:
        pattern = re.compile(source, re.IGNORECASE)
    except re.error as error:
        raise ConfigError(f"{path}: guard pattern {source!r} is not a regular expression: {error}") from error
    if pattern.search(""):
        raise ConfigError(f"{path}: guard pattern {source!r} matches the empty string, so it would refuse every line")
    return pattern
