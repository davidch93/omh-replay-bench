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
    OmhRelease,
    Served,
    ServedAgent,
    ServedPlugin,
)
from replay_bench.domain.parse import FormatError, parse_host_base, parse_served

ARM = Arm(
    name="example",
    role="reviewer",
    brief="briefed",
    opencode="2.4.2",
    omh=OmhRelease(version="4.9.0"),
    limits=Limits(timeout_s=60, budget_usd=1),
    model="gateway/model-large#high",
)
RECORD = HostRecord(
    arm="/arms/example.toml",
    arm_sha256="a" * 64,
    opencode="2.4.2",
    omh=OmhRelease(version="4.9.0"),
    base_sha256="b" * 64,
    config_sha256="c" * 64,
)
BUNDLE_DIR = "/hosts/example/omh/dist"
OMH = ServedPlugin(source="package", status="active", id="oh-my-hogwarts", target="@org/omh@4.9.0", version="4.9.0")
REVIEWER = ServedAgent(id="reviewer", model="gateway/model-large#high", system_sha256="d" * 64, steps=50)
SERVED = Served(opencode="2.4.2", plugins=(ServedPlugin(source="builtin", status="active"), OMH), agents=(REVIEWER,))


def problems(
    served: Served,
    arm: Arm = ARM,
    record: HostRecord = RECORD,
    bundle_now: str | None = None,
    config_now: str = RECORD.config_sha256,
) -> list[str]:
    found = host.served_problems(
        arm, record, served, host="example", bundle_dir=BUNDLE_DIR, bundle_now=bundle_now, config_now=config_now
    )
    return [problem.rule for problem in found]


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

    assert host.host_config(arm, base, "@org/omh@4.9.0") == {
        "$schema": host.CONFIG_SCHEMA,
        "providers": {"gateway": {"name": "Gateway"}},
        "model": "gateway/b",
        "agents": {
            "title": {"x": 1, "model": "gateway/small"},
            "reviewer": {"model": "gateway/model-large#high", "steps": 10},
        },
        "plugin": [["@org/omh@4.9.0", {"budgets": {"ceilingUSD": 20}}]],
    }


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


def test_the_cli_version_and_the_listening_url_read_as_opencode_2_4_2_prints_them() -> None:
    assert host.cli_version("opencode v2.4.2\n") == "2.4.2"
    assert host.listening_url("starting\nserver listening on http://127.0.0.1:61340\n") == "http://127.0.0.1:61340"


def test_a_host_serving_its_arm_has_no_problem() -> None:
    assert problems(SERVED) == []


@pytest.mark.parametrize(
    ("served", "rule"),
    [
        (dataclasses.replace(SERVED, opencode="2.4.1"), "opencode-version"),
        (dataclasses.replace(SERVED, agents=()), "agent-missing"),
        (dataclasses.replace(SERVED, plugins=(OMH, dataclasses.replace(OMH, target="@x/y@1.0.0"))), "omh-missing"),
        (dataclasses.replace(SERVED, plugins=(dataclasses.replace(OMH, version="4.8.0"),)), "omh-differs"),
    ],
    ids=["cli", "agent", "two-plugins", "release"],
)
def test_each_difference_from_the_arm_is_named(served: Served, rule: str) -> None:
    assert problems(served) == [rule]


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
    ids=["same", "rebuilt", "gone", "not-the-copy", "a-release"],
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

    served = parse_served("2.4.2", plugins, agents, Path("host.json"))

    assert served.plugins[1] == ServedPlugin(source="local", status="failed", path="/d", error="boom")
    assert [(agent.id, agent.model, agent.steps, agent.system_sha256) for agent in served.agents] == [
        ("build", None, None, None),
        ("reviewer", "p/m#high", 50, hashlib.sha256(b"S").hexdigest()),
    ]


@pytest.mark.parametrize(
    ("value", "names"),
    [({"plugin": []}, "plugin: the host's plugin entry"), ({"model": float("nan")}, "model: nan has no JSON form")],
    ids=["plugin", "nan"],
)
def test_a_config_base_is_refused_where_the_host_builds_the_key_or_json_cannot_hold_it(
    value: dict[str, object], names: str
) -> None:
    with pytest.raises(FormatError, match=names):
        parse_host_base(value, Path("base.json"))
