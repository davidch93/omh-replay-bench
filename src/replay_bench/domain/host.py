"""What a scratch host is built from and what it must serve: its generated config, the provider whose key it takes,
the paths it refuses to live under, and each way what it serves can differ from its arm.

Pure: `adapters/host.py` does the building, and asks this module what to build and whether the result fits.
"""

import re
from collections.abc import Mapping, Sequence
from pathlib import PurePath

from replay_bench.domain.checks import Problem
from replay_bench.domain.model import ROLE_AGENTS, Arm, HostBundle, HostRecord, JsonValue, OmhRelease, Served

CONFIG_SCHEMA = "https://opencode.ai/config.json"

HOST_BINARY = "opencode-host"
"""The name a host's own OpenCode CLI is linked under in its `bin/`."""
OFF_PATH = ("gh", "glab", "opencode")
"""Programs that must not resolve on a host's `PATH` from the maintainer's tools: a live forge answers with the state
after review, and a second OpenCode would reach the live service on its fixed port. `bench run` puts its own replay
`gh` in the host's `bin/`, which answers from the item alone."""

LISTENING = re.compile(r"listening on (http://\S+)", re.IGNORECASE)
"""The line `opencode serve` writes once it accepts connections; with `--port 0` it is the only place the port is
named."""

CLI_VERSION = re.compile(r"v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)\s*$")
"""The version at the end of `opencode --version`'s output, which 2.4.2 prints as `opencode v2.4.2`."""

LOADED = ("active", "failed")
"""The plugin states that end a load."""


def agent_of(arm: Arm) -> str:
    return ROLE_AGENTS[arm.role]


def credential_integration(arm: Arm, default: str | None) -> str | None:
    """The provider whose API key the host takes: the one the arm's model pin names, or else `default`, the config's
    provider for an arm that leaves the model to OMH's tier binding."""
    return arm.model.split("/", 1)[0] if arm.model is not None else default


def plugin_spec(arm: Arm, *, package: str | None, bundle_dir: PurePath) -> str:
    """The host's plugin entry for OMH: the release's npm spec, or the host's own copy of the bundle as a `file://`
    path. A release needs `package`, which only the config names."""
    if isinstance(arm.omh, OmhRelease):
        if package is None:
            raise ValueError("a release needs the OMH package name")
        return f"{package}@{arm.omh.version}"
    return f"file://{bundle_dir}"


def host_config(arm: Arm, base: Mapping[str, JsonValue], spec: str) -> dict[str, JsonValue]:
    """The host's `opencode.jsonc`: `base`, then OMH's plugin entry with the arm's options, then the arm's model pin
    on its role's agent, then the arm's overlay. A table merges key by key; any other value replaces the one before."""
    config: dict[str, JsonValue] = {"$schema": CONFIG_SCHEMA}
    config = merge(config, base)
    config["plugin"] = [[spec, dict(arm.omh_options)]]
    if arm.model is not None:
        config = merge(config, {"agents": {agent_of(arm): {"model": arm.model}}})
    return merge(config, arm.overlay)


def merge(base: Mapping[str, JsonValue], overlay: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    merged = dict(base)
    for key, value in overlay.items():
        held = merged.get(key)
        merged[key] = merge(held, value) if isinstance(held, dict) and isinstance(value, dict) else value
    return merged


def hosts_root_refusal(
    hosts_root: PurePath, data_root: PurePath, corpora: str, field_roots: Sequence[PurePath] = ()
) -> str | None:
    """Why the hosts root cannot hold hosts, or None. A host home inside the data root or a field root, or on any path
    that names the corpora directory, puts that path in every path a tool call touches and every brief names, so the
    runner's leak audit would flag them all. Every root arrives resolved, so a symlink cannot hide one."""
    if hosts_root == data_root or data_root in hosts_root.parents:
        return f"hosts root {hosts_root} is inside the data root {data_root}"
    if corpora.lower() in str(hosts_root).lower():
        return f"hosts root {hosts_root} names the corpora directory {corpora}"
    for root in field_roots:
        if hosts_root == root or root in hosts_root.parents:
            return f"hosts root {hosts_root} is inside the field root {root}"
    return None


def listening_url(log: str) -> str | None:
    match = LISTENING.search(log)
    return match.group(1) if match else None


def cli_version(output: str) -> str | None:
    match = CLI_VERSION.search(output.strip())
    return match.group(1) if match else None


def loaded(served: Served) -> bool:
    """Whether the host has loaded the directory it was asked about. It loads one on its first request there, and
    until then lists no plugins and no agents. A plugin not yet active or failed is still loading."""
    plugins = [plugin for plugin in served.plugins if plugin.source != "builtin"]
    return bool(served.plugins and served.agents) and all(plugin.status in LOADED for plugin in plugins)


def served_problems(
    arm: Arm,
    record: HostRecord,
    served: Served,
    *,
    host: str,
    bundle_dir: str,
    bundle_now: str | None,
    config_now: str,
) -> list[Problem]:
    """Each way what host `host`, as `record` describes it, serves differently from what `arm` asks for. `bundle_dir`
    is the host's copy of a bundle, and `bundle_now` the tree hash of the arm's bundle as it is now, None for a release
    arm. `config_now` is the sha256 of the `opencode.jsonc` the arm builds on the config base as it is now: OMH's
    options, the overlay and the base reach nothing the host serves, so only the config it was built with shows them.
    No problem means a run of the arm on this host replays the arm."""
    where = f"host {host}"
    problems: list[Problem] = []
    if served.opencode != arm.opencode:
        problems.append(
            Problem(rule="opencode-version", where=where, detail=f"serves {served.opencode}, arm {arm.opencode}")
        )
    if config_now != record.config_sha256:
        detail = (
            f"built with opencode.jsonc {record.config_sha256[:12]}, the arm and the config base now build "
            f"{config_now[:12]}: bench host down, then up"
        )
        problems.append(Problem(rule="config-differs", where=where, detail=detail))
    problems += _omh_problems(arm, record, served, where, bundle_dir=bundle_dir, bundle_now=bundle_now)
    agent = agent_of(arm)
    found = next((served_agent for served_agent in served.agents if served_agent.id == agent), None)
    if found is None:
        problems.append(Problem(rule="agent-missing", where=where, detail=f"no agent {agent} is served"))
    elif arm.model is not None and found.model != arm.model:
        problems.append(
            Problem(rule="model-differs", where=where, detail=f"{agent} runs {found.model}, arm pins {arm.model}")
        )
    return problems


def _omh_problems(
    arm: Arm, record: HostRecord, served: Served, where: str, *, bundle_dir: str, bundle_now: str | None
) -> list[Problem]:
    loaded = [plugin for plugin in served.plugins if plugin.source != "builtin"]
    if len(loaded) != 1:
        named = ", ".join(plugin.target or plugin.path or plugin.source for plugin in loaded) or "none"
        return [Problem(rule="omh-missing", where=where, detail=f"serves one plugin beside its built-ins, not {named}")]
    plugin = loaded[0]
    if plugin.status != "active":
        reason = f": {plugin.error}" if plugin.error else ""
        return [Problem(rule="omh-failed", where=where, detail=f"OMH is {plugin.status}{reason}")]
    if isinstance(arm.omh, OmhRelease):
        if plugin.source != "package" or plugin.version != arm.omh.version:
            serves = f"release {plugin.version}" if plugin.source == "package" else f"a {plugin.source} build"
            return [Problem(rule="omh-differs", where=where, detail=f"serves {serves}, arm OMH {arm.omh.version}")]
        return []
    if plugin.source != "local" or plugin.path != bundle_dir or not isinstance(record.omh, HostBundle):
        serves = f"release {plugin.version}" if plugin.source == "package" else f"{plugin.source} {plugin.path}"
        return [Problem(rule="omh-differs", where=where, detail=f"serves {serves}, not its copy of the arm's bundle")]
    if bundle_now != record.omh.tree_hash:
        now = bundle_now[:12] if bundle_now else "gone"
        detail = f"serves bundle {record.omh.tree_hash[:12]}, the arm's bundle is now {now}"
        return [Problem(rule="omh-differs", where=where, detail=detail)]
    return []
