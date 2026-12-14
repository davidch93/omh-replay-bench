"""`domain.host`: the config a host is built from, the provider whose key it takes, the hosts roots it refuses, and
the ways what it serves can differ from its arm; with the parsers of what a host records and serves."""

import dataclasses
import hashlib
from pathlib import Path, PurePath

import pytest

from replay_bench import config
from replay_bench.domain import host
from replay_bench.domain.model import (
    Arm,
    HostBundle,
    HostRecord,
    JsonValue,
    Limits,
    OmhBundle,
    OmhCommit,
    Served,
    ServedAgent,
    ServedPlugin,
)
from replay_bench.domain.parse import FormatError, parse_host_base, parse_served

COMMIT, OTHER_COMMIT = "1" * 40, "2" * 40
ARM = Arm(
    name="example",
    role="reviewer",
    brief="blind",
    opencode="2.5.1",
    omh=OmhCommit(commit=COMMIT),
    limits=Limits(timeout_s=60, budget_usd=1),
    model="gateway/model-large#high",
)
NONE_ARM = dataclasses.replace(ARM, name="none-model-large", omh=None)
RECORD = HostRecord(
    arm="/arms/example.toml",
    arm_sha256="a" * 64,
    opencode="2.5.1",
    omh=OmhCommit(commit=COMMIT),
    base_sha256="b" * 64,
    config_sha256="c" * 64,
)
TREES = PurePath("/hosts/.omh")
BUNDLE_DIR = "/hosts/example/omh/dist"
BUILTIN = ServedPlugin(source="builtin", status="active", id="opencode.agent")
OMH = ServedPlugin(source="local", status="active", id="omh", path=f"/hosts/.omh/{COMMIT}/packages/opencode2")
STRAY = ServedPlugin(source="local", status="active", id="stray", path="/elsewhere/stray")
REVIEWER = ServedAgent(id="reviewer", model="gateway/model-large#high", system_sha256="d" * 64, steps=50)
SERVED = Served(opencode="2.5.1", plugins=(BUILTIN, OMH), agents=(REVIEWER,))


def found(
    served: Served,
    arm: Arm = ARM,
    record: HostRecord = RECORD,
    bundle_now: str | None = None,
    config_now: str = RECORD.config_sha256,
) -> list[str]:
    """Each problem as `bench host check` prints it."""
    plugin = host.plugin_dir(arm, trees=TREES, bundle=PurePath(BUNDLE_DIR))
    return [
        str(problem)
        for problem in host.served_problems(
            arm, record, served, host="example", plugin=plugin, bundle_now=bundle_now, config_now=config_now
        )
    ]


def problems(
    served: Served,
    arm: Arm = ARM,
    record: HostRecord = RECORD,
    bundle_now: str | None = None,
    config_now: str = RECORD.config_sha256,
) -> list[str]:
    """Each problem's rule."""
    return [line.split(": ")[1] for line in found(served, arm, record, bundle_now, config_now)]


def test_the_config_is_the_base_then_omh_then_the_pin_then_the_overlay() -> None:
    arm = dataclasses.replace(
        ARM,
        omh_options={"budgets": {"ceilingUSD": 20}},
        overlay={"agents": {"reviewer": {"steps": 10}, "title": {"model": "gateway/small"}}, "model": "gateway/b"},
    )
    base: dict[str, JsonValue] = {
        "providers": {"gateway": {"name": "Gateway"}},
        "model": "gateway/a",
        "agents": {"title": {"x": 1}},
    }

    assert host.host_config(arm, base, PurePath("/hosts/.omh/1/packages/opencode2")) == {
        "$schema": host.CONFIG_SCHEMA,
        "providers": {"gateway": {"name": "Gateway"}},
        "model": "gateway/b",
        "agents": {
            "title": {"x": 1, "model": "gateway/small"},
            "reviewer": {"model": "gateway/model-large#high", "steps": 10},
        },
        "plugins": [{"package": "file:///hosts/.omh/1/packages/opencode2", "options": {"budgets": {"ceilingUSD": 20}}}],
    }


def test_an_arm_on_no_omh_lists_no_plugin() -> None:
    config = host.host_config(NONE_ARM, {"model": "gateway/a"}, None)

    assert config == {
        "$schema": host.CONFIG_SCHEMA,
        "model": "gateway/a",
        "agents": {"reviewer": {"model": "gateway/model-large#high"}},
    }


@pytest.mark.parametrize(
    ("omh", "plugin"),
    [
        (OmhCommit(commit=COMMIT), f"/hosts/.omh/{COMMIT}/packages/opencode2"),
        (OmhBundle(dist=PurePath("/build/dist")), "/hosts/example/omh/dist"),
        (None, None),
    ],
    ids=["commit", "bundle", "none"],
)
def test_a_host_loads_a_commit_from_its_staged_tree_and_a_bundle_from_its_own_copy(
    omh: OmhCommit | OmhBundle | None, plugin: str | None
) -> None:
    found = host.plugin_dir(dataclasses.replace(ARM, omh=omh), trees=TREES, bundle=PurePath(BUNDLE_DIR))

    assert (str(found) if found else None) == plugin


@pytest.mark.parametrize(
    ("model", "default", "integration"),
    [("gateway/model#high", "other", "gateway"), (None, "other", "other"), (None, None, None)],
    ids=["pinned", "unpinned", "unpinned-no-default"],
)
def test_a_host_takes_the_key_of_the_provider_its_model_runs_on(
    model: str | None, default: str | None, integration: str | None
) -> None:
    assert host.credential_integration(dataclasses.replace(ARM, model=model), default) == integration


@pytest.mark.parametrize(
    ("hosts_root", "refused"),
    [
        ("/data/hosts", "inside the data root"),
        ("/data", "inside the data root"),
        (f"/srv/{config.CORPORA.upper()}/hosts", "names the corpora directory"),
        ("/data-hosts", None),
        ("/state/hosts", None),
    ],
    ids=["inside", "same", "corpora", "prefix-sibling", "elsewhere"],
)
def test_a_hosts_root_is_refused_inside_the_data_root_or_on_a_corpora_path(
    hosts_root: str, refused: str | None
) -> None:
    reason = host.hosts_root_refusal(PurePath(hosts_root), PurePath("/data"), config.CORPORA)

    assert (reason is not None and refused in reason) if refused else reason is None


@pytest.mark.parametrize(("hosts_root", "refused"), [("/field/hosts", True), ("/field", True), ("/fields", False)])
def test_a_hosts_root_is_refused_inside_a_field_root(hosts_root: str, refused: bool) -> None:
    reason = host.hosts_root_refusal(PurePath(hosts_root), PurePath("/data"), config.CORPORA, [PurePath("/field")])

    assert (reason is not None and "inside the field root /field" in reason) if refused else reason is None


def test_the_cli_version_and_the_listening_url_read_as_opencode_2_5_1_prints_them() -> None:
    assert host.cli_version("opencode v2.5.1\n") == "2.5.1"
    assert host.listening_url("starting\nserver listening on http://127.0.0.1:61340\n") == "http://127.0.0.1:61340"


def test_a_host_serving_its_arm_has_no_problem() -> None:
    assert problems(SERVED) == []


@pytest.mark.parametrize(
    ("served", "rule"),
    [
        (dataclasses.replace(SERVED, opencode="2.5.0"), "opencode-version"),
        (dataclasses.replace(SERVED, agents=()), "agent-missing"),
        (dataclasses.replace(SERVED, plugins=(BUILTIN,)), "omh-missing"),
        (dataclasses.replace(SERVED, plugins=(BUILTIN, OMH, STRAY)), "omh-missing"),
        (dataclasses.replace(SERVED, plugins=(BUILTIN, dataclasses.replace(OMH, status="failed"))), "omh-failed"),
        (dataclasses.replace(SERVED, plugins=(BUILTIN, STRAY)), "omh-differs"),
    ],
    ids=["cli", "agent", "no-omh", "two-plugins", "failed", "elsewhere"],
)
def test_each_difference_from_the_arm_is_named(served: Served, rule: str) -> None:
    assert problems(served) == [rule]


def test_a_host_staged_from_another_commit_than_the_arms_is_named_by_both() -> None:
    record = dataclasses.replace(RECORD, omh=OmhCommit(commit=OTHER_COMMIT))

    assert found(SERVED, record=record) == [
        f"host example: omh-differs: serves commit {OTHER_COMMIT[:12]}, arm commit {COMMIT[:12]}"
    ]


def test_an_arm_on_no_omh_passes_on_a_host_serving_only_built_ins() -> None:
    served = dataclasses.replace(SERVED, plugins=(BUILTIN,))

    assert found(served, NONE_ARM, dataclasses.replace(RECORD, omh=None)) == []


def test_an_arm_on_no_omh_names_any_plugin_its_host_loads() -> None:
    served = dataclasses.replace(SERVED, plugins=(BUILTIN, STRAY))

    assert found(served, NONE_ARM, dataclasses.replace(RECORD, omh=None)) == [
        "host example: plugin-loaded: serves local /elsewhere/stray: the arm runs OpenCode alone"
    ]


def test_a_commit_arm_on_a_host_staged_with_no_omh_is_named() -> None:
    served = dataclasses.replace(SERVED, plugins=(BUILTIN, OMH))

    assert found(served, record=dataclasses.replace(RECORD, omh=None)) == [
        f"host example: omh-differs: serves none, arm commit {COMMIT[:12]}"
    ]


def test_an_unpinned_arm_takes_whatever_model_its_agent_is_served() -> None:
    other = dataclasses.replace(REVIEWER, model="gateway/model-small")

    assert problems(dataclasses.replace(SERVED, agents=(other,)), dataclasses.replace(ARM, model=None)) == []


@pytest.mark.parametrize(
    ("plugin", "bundle_now", "found"),
    [
        (ServedPlugin(source="local", status="active", path=BUNDLE_DIR), "e" * 64, []),
        (ServedPlugin(source="local", status="active", path=BUNDLE_DIR), "f" * 64, ["omh-differs"]),
        (ServedPlugin(source="local", status="active", path=BUNDLE_DIR), None, ["omh-differs"]),
        (ServedPlugin(source="local", status="active", path="/build/dist"), "e" * 64, ["omh-differs"]),
        (OMH, "e" * 64, ["omh-differs"]),
    ],
    ids=["same", "rebuilt", "gone", "not-the-copy", "a-commits-tree"],
)
def test_a_bundle_host_serves_its_own_copy_of_the_arms_bundle_as_it_is_now(
    plugin: ServedPlugin, bundle_now: str | None, found: list[str]
) -> None:
    arm = dataclasses.replace(ARM, omh=OmhBundle(dist=PurePath("/build/dist")))
    record = dataclasses.replace(RECORD, omh=HostBundle(source="/build/dist", tree_hash="e" * 64))

    assert problems(dataclasses.replace(SERVED, plugins=(plugin,)), arm, record, bundle_now) == found


def test_what_a_host_serves_parses_into_the_facts_a_run_rests_on() -> None:
    plugins = {
        "data": [
            {"id": "opencode.agent", "source": {"type": "builtin"}, "state": {"status": "active"}},
            {"source": {"type": "local", "path": "/d"}, "state": {"status": "failed", "error": "boom", "ref": "e"}},
        ]
    }
    agents = {
        "location": {"directory": "/w"},
        "data": [
            {"id": "build", "model": None, "steps": None},
            {"id": "reviewer", "model": {"id": "m", "providerID": "p", "variant": "high"}, "system": "S", "steps": 50},
        ],
    }

    served = parse_served("2.5.1", plugins, agents, Path("host.json"))

    assert served.plugins[1] == ServedPlugin(source="local", status="failed", path="/d", error="boom")
    assert [(agent.id, agent.model, agent.steps, agent.system_sha256) for agent in served.agents] == [
        ("build", None, None, None),
        ("reviewer", "p/m#high", 50, hashlib.sha256(b"S").hexdigest()),
    ]


@pytest.mark.parametrize(
    ("value", "names"),
    [
        ({"plugin": []}, "plugin: a host's plugins are built"),
        ({"plugins": []}, "plugins: a host's plugins are built"),
        ({"model": float("nan")}, "model: nan has no JSON form"),
    ],
    ids=["plugin", "plugins", "nan"],
)
def test_a_config_base_is_refused_where_the_host_builds_the_key_or_json_cannot_hold_it(
    value: dict[str, object], names: str
) -> None:
    with pytest.raises(FormatError, match=names):
        parse_host_base(value, Path("base.json"))
