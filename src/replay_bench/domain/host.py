"""What a scratch host is built from and what it must serve: its generated config, where it loads OMH from, the
provider it signs in to, the paths it refuses to live under, and each way what it serves can differ from its arm.

Pure: `adapters/host.py` does the building, and asks this module what to build and whether the result fits.
"""

import re
from collections.abc import Mapping, Sequence
from pathlib import PurePath

from replay_bench.domain.checks import Problem
from replay_bench.domain.model import (
    Arm,
    HostBundle,
    HostRecord,
    JsonValue,
    OmhBundle,
    OmhCommit,
    Served,
    ServedPlugin,
)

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
"""The version at the end of `opencode --version`'s output, which 2.5.1 prints as `opencode v2.5.1`."""

LOADED = ("active", "failed")
"""The plugin states that end a load."""

CLAUDE_AGENT = "claude-agent"
"""The provider that runs its models through Claude Code, on the maintainer's subscription. A host on it signs in with
a setup token, where a host on any other provider takes its API key."""

OMH_PLUGIN = PurePath("packages", "opencode2")
"""Where an omh tree holds its OpenCode plugin: the package a host on an omh commit loads, from its sources."""


def agent_of(arm: Arm) -> str:
    """The host agent the arm's role runs as: the one a model pin applies to, and the one `bench host check` reads. A
    quest goes to the agent a user talks to: OMH's Conductor, or OpenCode's own `build` where the arm has no OMH."""
    if arm.role == "quest":
        return "build" if arm.omh is None else "conductor"
    return arm.role


def credential_integration(arm: Arm, default: str | None) -> str | None:
    """The provider the host signs in to: the one the arm's model pin names, or else `default`, the config's provider
    for an arm that leaves the model to OMH's tier binding."""
    return arm.model.split("/", 1)[0] if arm.model is not None else default


def plugin_dir(arm: Arm, *, trees: PurePath, bundle: PurePath) -> PurePath | None:
    """Where a host loads `arm`'s OMH from: the plugin package of the commit's tree among the staged `trees`, one
    directory per commit, or the host's own copy of the bundle at `bundle`; None for OpenCode alone, and for a critic,
    whose commit only prints its briefs. Every host on a commit loads the same path, so it builds the same config."""
    if arm.role == "critic":
        return None
    match arm.omh:
        case OmhCommit(commit=commit):
            return trees / commit / OMH_PLUGIN
        case OmhBundle():
            return bundle
        case None:
            return None


def host_config(arm: Arm, base: Mapping[str, JsonValue], plugin: PurePath | None) -> dict[str, JsonValue]:
    """The host's `opencode.jsonc`: `base`, then OMH's plugin entry from `plugin` with the arm's options, where it
    loads OMH, then the arm's model pin on its role's agent, then the arm's overlay. A table merges key by key; any
    other value replaces the one before."""
    config: dict[str, JsonValue] = {"$schema": CONFIG_SCHEMA}
    config = merge(config, base)
    if plugin is not None:
        config["plugins"] = [{"package": f"file://{plugin}", "options": dict(arm.omh_options)}]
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


def unlisted(model: str, listed: Sequence[str]) -> str | None:
    """Why a host that lists the models `listed` cannot run the pin `model`, naming the models of its provider it does
    list; None where it can. A variant is the model's own, so the list names it without one."""
    wanted = model.split("#", 1)[0]
    if wanted in listed:
        return None
    provider = wanted.split("/", 1)[0]
    offered = ", ".join(sorted(each for each in listed if each.split("/", 1)[0] == provider))
    return f"does not list {wanted}, which the arm pins: it lists {offered or f'no model of {provider}'}"


def served_problems(
    arm: Arm,
    record: HostRecord,
    served: Served,
    *,
    host: str,
    plugin: PurePath | None,
    bundle_now: str | None,
    config_now: str,
) -> list[Problem]:
    """Each way what host `host`, as `record` describes it, serves differently from what `arm` asks for. `plugin` is
    where the host loads the arm's OMH from, as `plugin_dir` gives it, and `bundle_now` the tree hash of the arm's
    bundle as it is now, None for any other arm. `config_now` is the sha256 of the `opencode.jsonc` the arm builds on
    the config base as it is now: OMH's options, the overlay and the base reach nothing the host serves, so only the
    config it was built with shows them. No problem means a run of the arm on this host replays the arm."""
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
    problems += _omh_problems(arm, record, served, where, plugin=plugin, bundle_now=bundle_now)
    agent = agent_of(arm)
    found = next((served_agent for served_agent in served.agents if served_agent.id == agent), None)
    if found is None:
        problems.append(Problem(rule="agent-missing", where=where, detail=f"no agent {agent} is served"))
    elif arm.model is not None and found.model != arm.model:
        problems.append(
            Problem(rule="model-differs", where=where, detail=f"{agent} runs {found.model}, arm pins {arm.model}")
        )
    return problems


def omh_shown(omh: OmhCommit | OmhBundle | HostBundle | None) -> str:
    """An OMH as a line names it: a commit, or a host's copy of a bundle, by its first 12 digits; an arm's bundle by
    its path; `none` for OpenCode alone."""
    match omh:
        case OmhCommit(commit=commit):
            return f"commit {commit[:12]}"
        case HostBundle(tree_hash=tree_hash):
            return f"bundle {tree_hash[:12]}"
        case OmhBundle(dist=dist):
            return f"bundle {dist}"
        case None:
            return "none"


def omh_json(omh: OmhCommit | HostBundle | None) -> JsonValue:
    """A staged OMH as a host's record and a run's manifest write it: null for none."""
    match omh:
        case OmhCommit(commit=commit):
            return {"commit": commit}
        case HostBundle(source=source, tree_hash=staged):
            return {"bundle": source, "tree_hash": staged}
        case None:
            return None


def _omh_problems(
    arm: Arm, record: HostRecord, served: Served, where: str, *, plugin: PurePath | None, bundle_now: str | None
) -> list[Problem]:
    loaded = [each for each in served.plugins if each.source != "builtin"]
    if plugin is None:
        if loaded:
            named = ", ".join(map(_named, loaded))
            return [Problem(rule="plugin-loaded", where=where, detail=f"serves {named}: the arm runs OpenCode alone")]
        if record.omh != arm.omh:
            detail = f"staged {omh_shown(record.omh)}, arm {omh_shown(arm.omh)}"
            return [Problem(rule="omh-differs", where=where, detail=detail)]
        return []
    if len(loaded) != 1:
        named = ", ".join(map(_named, loaded)) or "none"
        return [Problem(rule="omh-missing", where=where, detail=f"serves one plugin beside its built-ins, not {named}")]
    (omh,) = loaded
    if omh.status != "active":
        reason = f": {omh.error}" if omh.error else ""
        return [Problem(rule="omh-failed", where=where, detail=f"OMH is {omh.status}{reason}")]
    match arm.omh, record.omh:
        case OmhCommit(commit=wanted), OmhCommit(commit=staged) if staged == wanted:
            pass
        case OmhBundle(), HostBundle(tree_hash=staged) if staged == bundle_now:
            pass
        case OmhBundle(), HostBundle(tree_hash=staged):
            detail = f"serves bundle {staged[:12]}, the arm's bundle is now {bundle_now[:12] if bundle_now else 'gone'}"
            return [Problem(rule="omh-differs", where=where, detail=detail)]
        case _:
            detail = f"serves {omh_shown(record.omh)}, arm {omh_shown(arm.omh)}"
            return [Problem(rule="omh-differs", where=where, detail=detail)]
    if omh.source != "local" or omh.path != str(plugin):
        detail = f"serves {_named(omh)}, not the arm's OMH at {plugin}"
        return [Problem(rule="omh-differs", where=where, detail=detail)]
    return []


def _named(plugin: ServedPlugin) -> str:
    return f"{plugin.source} {plugin.target or plugin.path or plugin.id or 'plugin'}"
