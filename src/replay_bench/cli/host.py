"""`bench host`: build, check, list and take down the scratch OpenCode hosts arms run on."""

import argparse
import hashlib
import logging
from pathlib import Path

from replay_bench import config
from replay_bench.adapters import credential, host, proc
from replay_bench.cli.common import (
    Commands,
    Exit,
    UsageError,
    host_base,
    host_home,
    hosts_root_refusal,
    load_config,
    served_check,
)
from replay_bench.domain import host as host_rules
from replay_bench.domain.model import Arm, HostBundle, HostRecord, OmhCommit, Served
from replay_bench.domain.parse import FormatError

log = logging.getLogger(__name__)


def add(commands: Commands) -> None:
    hosts = commands.add_parser("host", help="the scratch OpenCode hosts arms run on")
    host_commands = hosts.add_subparsers(title="commands", metavar="<command>", required=True)

    up = host_commands.add_parser(
        "up",
        help="build and start a scratch host for an arm",
        description="Build a scratch OpenCode host for the arm under the hosts root, copy its provider's one "
        "credential row from the live store into the host's own, and start its server, with your setup token where the "
        f"provider is {host_rules.CLAUDE_AGENT}. Exit 3 if any step fails, leaving the home with no server running, no "
        "credential row and no token in it.",
    )
    up.add_argument("arm", type=Path, help="the arm's TOML file")
    up.add_argument("--name", help="the host's name; default: the arm's name")
    up.set_defaults(handler=_host_up)

    check = host_commands.add_parser(
        "check",
        help="check what a host serves against an arm",
        description="Ask the host's server what it serves, print it, and exit 1 if it differs from the arm: the CLI "
        "version, OMH's commit or bundle (or no plugin, for a critic or an arm with no [omh]), and the role's agent "
        "and its pinned model. It also exits 1 when the arm and the config's [host] base now build another "
        "opencode.jsonc than the host was built with, since OMH's options and the overlay show in nothing the host "
        "serves.",
    )
    check.add_argument("name", help="the host")
    check.add_argument("--arm", type=Path, help="the arm to check against; default: the one the host was built for")
    check.set_defaults(handler=_host_check)

    down = host_commands.add_parser(
        "down",
        help="stop a host and remove its credential",
        description="Stop the host's server, delete its credential row, vacuum its store and check that no file of "
        "its home holds the key or the setup token, then remove its password and its copy of the token. Exit 1 if "
        "either is still there, which --purge then removes with the home.",
    )
    down.add_argument("name", help="the host")
    down.add_argument("--purge", action="store_true", help="remove the host's home too, and its checkouts")
    down.set_defaults(handler=_host_down)

    listing = host_commands.add_parser("list", help="list the hosts under the hosts root")
    listing.set_defaults(handler=_host_list)


def _host_up(args: argparse.Namespace) -> int:
    if (loaded := load_config()) is None:
        return Exit.USAGE
    try:
        arm = config.load_arm(args.arm)
        name = args.name or arm.name
        home = host_home(loaded, name)
        build = _build(loaded, arm, args.arm)
    except (config.ConfigError, UsageError) as error:
        log.error("host up: %s", error)
        return Exit.USAGE
    if refusal := hosts_root_refusal(loaded):
        log.error("host up: %s: set [roots] hosts elsewhere", refusal)
        return Exit.REFUSED
    try:
        record = host.up(
            home, build, cli_root=loaded.hosts_root / host.CLI_CACHE, omh_root=loaded.hosts_root / host.OMH_CACHE
        )
    except host.HostExists as error:
        log.error("host up: %s", error)
        return Exit.REFUSED
    except (host.HostError, credential.CredentialError, proc.ProcError, OSError) as error:
        log.error("host up: %s", error)
        if home.record.is_file():
            log.error("host up: its home is kept for its log, %s: bench host down %s --purge", home.log, name)
        return Exit.REFUSED
    server = record.server
    print(f"host {name} up at {server.url if server else '?'}, pid {server.pid if server else '?'}")
    print(f"  {_omh_text(record.omh)} on OpenCode {record.opencode}; credential {_credential_text(record)}")
    print(f"  next: bench host check {name}")
    return Exit.OK


def _build(loaded: config.Config, arm: Arm, arm_path: Path) -> host.Build:
    """What `bench host up` builds from: the arm, and the config's [host] values it needs.

    Raises:
        UsageError: the config lacks a value this arm needs, or its base file is unusable.
    """
    settings = loaded.host
    base, base_sha256 = host_base(settings)
    if isinstance(arm.omh, OmhCommit) and settings.omh_repo is None:
        raise UsageError(f"arm {arm.name} is on an omh commit: name a local clone of omh, [host] omh_repo")
    try:
        arm_bytes = arm_path.read_bytes()
    except OSError as error:
        raise UsageError(str(error)) from error
    integration = host_rules.credential_integration(arm, settings.credential)
    if integration is None:
        raise UsageError(f"arm {arm.name} pins no model: name the provider whose key a host takes, [host] credential")
    if integration == host_rules.CLAUDE_AGENT and settings.claude_token is None:
        raise UsageError(
            f"arm {arm.name} runs on {integration}: save what `claude setup-token` prints in a file only you can read, "
            "and name it, [host] claude_token"
        )
    return host.Build(
        arm=arm,
        arm_path=arm_path.absolute(),
        arm_sha256=hashlib.sha256(arm_bytes).hexdigest(),
        base=base,
        base_sha256=base_sha256,
        integration=integration,
        claude_token=settings.claude_token,
        omh_repo=settings.omh_repo,
        live_store=settings.live_store,
        tools=settings.tools,
        search_path=settings.search_path,
        env=settings.env,
    )


def _host_check(args: argparse.Namespace) -> int:
    if (loaded := load_config()) is None:
        return Exit.USAGE
    try:
        home = host_home(loaded, args.name)
        record = host.read(home)
        arm = config.load_arm(args.arm or Path(record.arm))
        base, _ = host_base(loaded.host)
    except (FormatError, config.ConfigError, UsageError) as error:
        log.error("host check: %s", error)
        return Exit.USAGE
    try:
        served, problems = served_check(loaded, arm, home, record, base)
    except (host.HostError, proc.ProcError) as error:
        log.error("host check: %s", error)
        return Exit.FOUND
    print("\n".join(_served_lines(args.name, record, arm, served)))
    print("\n".join(map(str, problems)) if problems else "problems: none")
    return Exit.FOUND if problems else Exit.OK


def _host_down(args: argparse.Namespace) -> int:
    if (loaded := load_config()) is None:
        return Exit.USAGE
    try:
        home = host_home(loaded, args.name)
        record = host.read(home)
    except (FormatError, UsageError) as error:
        log.error("host down: %s", error)
        return Exit.USAGE
    try:
        done = host.down(home, record, live_store=loaded.host.live_store, purge=args.purge)
    except (host.HostError, proc.ProcError) as error:
        log.error("host down: %s", error)
        return Exit.FOUND
    pid = record.server.pid if record.server else None
    server = {
        None: "no server recorded",
        "stopped": f"server {pid} stopped",
        "killed": f"server {pid} killed after {host.STOP_GRACE_S:g}s",
        "not running": f"server {pid} was not running",
        "not this host's": f"process {pid} is not this host's server: left running",
    }[done.server]
    print(f"host {args.name}: {server}")
    if done.leftovers and done.purged:
        print(f"host {args.name}: the credential key was still in {', '.join(done.leftovers)}: removed with the home")
        log.error("host down: the home held the key outside its credential rows")
        return Exit.FOUND
    if done.leftovers:
        print(f"host {args.name}: the credential key is still in {', '.join(done.leftovers)}")
        log.error(
            "host down: the key outlived its row: bench host down %s again once those files no longer hold it, or with "
            "--purge to remove them with the home",
            args.name,
        )
        return Exit.FOUND
    rows = f"{done.deleted} credential row{'s' * (done.deleted != 1)} deleted"
    print(f"host {args.name}: {rows}; the store vacuumed, and no file of the home holds a key")
    if done.purged:
        print(f"host {args.name}: home removed")
    if done.server == "not this host's":
        log.error("host down: the recorded process id now names another process, which was left running")
        return Exit.REFUSED
    return Exit.OK


def _host_list(_args: argparse.Namespace) -> int:
    if (loaded := load_config()) is None:
        return Exit.USAGE
    names = host.names(loaded.hosts_root)
    if not names:
        print(f"no hosts under {loaded.hosts_root}")
    for name in names:
        home = host.home(loaded.hosts_root, name)
        try:
            record = host.read(home)
            rows = credential.count(home.store)
        except (FormatError, credential.CredentialError) as error:
            print(f"{name}: unreadable: {error}")
            continue
        held = "no store" if rows is None else f"{rows} credential row{'s' * (rows != 1)}"
        print(f"{name}: {host.state(home, record)}, OpenCode {record.opencode}, {_omh_text(record.omh)}, {held}")
    return Exit.OK


def _served_lines(name: str, record: HostRecord, arm: Arm, served: Served) -> list[str]:
    url = record.server.url if record.server else "?"
    staged = f"OMH commit {record.omh.commit}" if isinstance(record.omh, OmhCommit) else _omh_text(record.omh)
    versions = f"OpenCode {served.opencode}" + (f", Claude Code {served.claude}" if served.claude else "")
    lines = [f"host {name} at {url}, checked against arm {arm.name}", f"  {versions}", f"  {staged}"]
    for plugin in served.plugins:
        if plugin.source != "builtin":
            named = plugin.version if plugin.source == "package" else plugin.path
            error = f" ({plugin.error})" if plugin.error else ""
            lines.append(f"  plugin {plugin.id or '?'}, {plugin.source} {named}: {plugin.status}{error}")
    agent = next((each for each in served.agents if each.id == host_rules.agent_of(arm)), None)
    if agent is not None:
        steps = f", steps {agent.steps}" if agent.steps is not None else ""
        system = f"system sha256 {agent.system_sha256}" if agent.system_sha256 else "no system prompt"
        lines.append(f"  agent {agent.id}: {agent.model or 'no model'}{steps}, {system}")
    return lines


def _omh_text(omh: OmhCommit | HostBundle | None) -> str:
    return "no OMH" if omh is None else f"OMH {host_rules.omh_shown(omh)}"


def _credential_text(record: HostRecord) -> str:
    held = record.credential
    return f"{held.integration} row {held.id}" if held else "none"
