"""`config`: where the config is read from, how an arm's bundle path resolves, and the config and arm files it
refuses rather than half-read."""

from pathlib import Path

import pytest

from replay_bench import config
from replay_bench.domain.model import Arm, Limits, OmhBundle, OmhCommit, Price


def test_an_absolute_xdg_config_home_is_used(tmp_path: Path) -> None:
    assert config.config_path({"XDG_CONFIG_HOME": str(tmp_path)}) == tmp_path / "omh-replay-bench" / "config.toml"


@pytest.mark.parametrize("env", [{}, {"XDG_CONFIG_HOME": ""}, {"XDG_CONFIG_HOME": "relative/dir"}])
def test_an_unset_empty_or_relative_xdg_config_home_falls_back_to_dot_config(env: dict[str, str]) -> None:
    assert config.config_path(env) == Path.home() / ".config" / "omh-replay-bench" / "config.toml"


def test_the_example_config_loads() -> None:
    assert config.load(Path(__file__).parents[1] / "config.example.toml") is not None


def test_a_missing_file_reads_as_none(tmp_path: Path) -> None:
    assert config.load(tmp_path / "config.toml") is None


def test_the_data_root_defaults_under_the_xdg_data_home(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[guard]\npatterns = []\n", encoding="utf-8")
    env = {"XDG_DATA_HOME": str(tmp_path / "share")}

    assert config.load(path, env) == config.defaults(env)
    assert config.defaults(env).data_root == tmp_path / "share" / config.DATA_ROOT


def test_the_temp_directory_is_read_as_tmpdir_names_it_and_resolved(tmp_path: Path) -> None:
    (tmp_path / "temp").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "temp")

    assert config.defaults({"TMPDIR": f"{tmp_path / 'link'}/"}).temp_dirs == (tmp_path / "link", tmp_path / "temp")


def test_a_relative_xdg_data_home_falls_back_to_dot_local_share() -> None:
    assert config.defaults({"XDG_DATA_HOME": "share"}).data_root == Path.home() / ".local" / "share" / config.DATA_ROOT


def test_hosts_and_their_live_sources_default_under_the_xdg_homes(tmp_path: Path) -> None:
    env = {name: str(tmp_path / name) for name in ("XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME")}
    loaded = config.defaults(env | {"PATH": "/opt/bin:/usr/bin"})

    assert loaded.hosts_root == tmp_path / "XDG_STATE_HOME" / "omh-replay-bench" / "hosts"
    assert loaded.host == config.HostConfig(
        live_store=tmp_path / "XDG_DATA_HOME" / "opencode" / "opencode.db",
        search_path="/opt/bin:/usr/bin",
    )


def test_the_keys_and_match_roots_default_under_the_xdg_state_home(tmp_path: Path) -> None:
    loaded = config.defaults({"XDG_STATE_HOME": str(tmp_path)})

    assert (loaded.keys_root, loaded.match_root) == (
        tmp_path / "omh-replay-bench" / "keys",
        tmp_path / "omh-replay-bench" / "match",
    )


def test_the_keys_and_match_roots_read_with_home_expanded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / "config.toml"
    path.write_text('[roots]\nkeys = "~/keys"\nmatch = "~/match"\n', encoding="utf-8")

    loaded = config.load(path)

    assert loaded is not None
    assert (loaded.keys_root, loaded.match_root) == (tmp_path / "keys", tmp_path / "match")


def test_a_headless_matcher_is_given_only_the_login_variables_the_shell_sets() -> None:
    env = {"HOME": "/mnt/a", "USER": "a", "ANTHROPIC_API_KEY": "sk-x", "PATH": "/usr/bin"}

    assert config.defaults(env).claude_env == {"HOME": "/mnt/a", "USER": "a"}
    assert config.defaults({"HOME": "/mnt/a"}).claude_env == {"HOME": "/mnt/a"}


def test_tools_are_not_found_in_the_virtual_environment_this_tool_runs_in() -> None:
    env = {"PATH": "/work/.venv/bin:/opt/bin:/usr/bin", "VIRTUAL_ENV": "/work/.venv"}

    assert config.defaults(env).host.search_path == "/opt/bin:/usr/bin"


def test_the_host_table_reads_into_its_typed_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / "config.toml"
    path.write_text(
        '[roots]\nhosts = "~/hosts"\n[host]\nbase = "~/base.json"\ncredential = "gateway"\n'
        'omh_repo = "~/src/omh"\nclaude_token = "~/token"\ntools = ["git"]\n'
        '[host.env]\nUV_CACHE_DIR = "~/uv"\nPLAIN = "x"\n',
        encoding="utf-8",
    )

    loaded = config.load(path, {"PATH": "/usr/bin"})

    assert loaded is not None
    assert (loaded.hosts_root, loaded.host.base, loaded.host.credential, loaded.host.omh_repo) == (
        tmp_path / "hosts",
        tmp_path / "base.json",
        "gateway",
        tmp_path / "src" / "omh",
    )
    assert loaded.host.claude_token == tmp_path / "token"
    assert (loaded.host.tools, loaded.host.env) == (("git",), {"UV_CACHE_DIR": str(tmp_path / "uv"), "PLAIN": "x"})


def test_a_configured_data_root_is_read_with_home_expanded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / "config.toml"
    path.write_text('[roots]\ndata = "~/bench-data"\n', encoding="utf-8")

    loaded = config.load(path)

    assert loaded is not None
    assert loaded.data_root == tmp_path / "bench-data"


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("[guard\n", "not valid TOML"),
        ("[gaurd]\npatterns = []\n", "unknown key gaurd"),
        ("[guard]\npattern = ['x']\n", "unknown key guard.pattern"),
        ("guard = 'x'\n", "[guard] must be a table"),
        ("[guard]\npatterns = 'x'\n", "guard.patterns must be a list of strings"),
        ("[guard]\npatterns = [1]\n", "guard.patterns must be a list of strings"),
        ("[guard]\npatterns = ['(unclosed']\n", "is not a regular expression"),
        ("[guard]\npatterns = ['x*']\n", "matches the empty string"),
        ("[roots]\nsets = '/srv'\n", "unknown key roots.sets"),
        ("[roots]\ndata = 'bench-data'\n", "roots.data must be an absolute path or start with ~"),
        ("[roots]\ndata = 1\n", "roots.data must be a path"),
        ("[host]\nport = 1\n", "unknown key host.port"),
        ("[host]\ntools = ['gh']\n", "host.tools cannot hold 'gh'"),
        ("[host]\ntools = ['/opt/bin/git']\n", "host.tools cannot hold '/opt/bin/git'"),
        ("[host]\nbase = 'base.json'\n", "host.base must be an absolute path or start with ~"),
        ("[host.env]\nHOME = '/x'\n", "[host.env] cannot set HOME"),
        ("[host.env]\nXDG_DATA_HOME = '/x'\n", "[host.env] cannot set XDG_DATA_HOME"),
        ("[host.env]\nCLAUDE_CODE_OAUTH_TOKEN = 'x'\n", "[host.env] cannot set CLAUDE_CODE_OAUTH_TOKEN"),
        ("[host]\nclaude_token = 'a-token'\n", "host.claude_token must be an absolute path or start with ~"),
        ("[host]\ncredential = ''\n", "host.credential must be a non-empty string"),
        ("[fields]\nroots = ['field']\n", "fields.roots[0] must be an absolute path or start with ~"),
        ("[fields]\nroots = '/srv/field'\n", "fields.roots must be a list of paths"),
        ("[prices]\n'p/m#high' = { input = 1, output = 1, cache_read = 0, cache_write = 0 }\n", "without a #variant"),
        ("[prices]\n'p/m' = { input = 1, output = 1, cache_read = 0 }\n", "prices.p/m.cache_write must be dollars"),
        ("[prices]\n'p/m' = { input = -1, output = 1, cache_read = 0, cache_write = 0 }\n", "prices.p/m.input must"),
        (
            "[prices]\n'p/m' = { input = 1, output = 1, cache_read = 0, cache_write = 0, reasoning = 1 }\n",
            "unknown key",
        ),
        ("[providers]\nbooked_zero = 'go'\n", "providers.booked_zero must be a list of provider ids"),
    ],
    ids=[
        "toml",
        "table",
        "key",
        "table-shape",
        "list-shape",
        "item-shape",
        "regex",
        "empty-match",
        "roots-key",
        "relative-root",
        "root-shape",
        "host-key",
        "forge-tool",
        "tool-path",
        "relative-base",
        "host-home",
        "host-xdg",
        "host-token",
        "token-for-its-path",
        "empty-credential",
        "relative-field-root",
        "field-roots-shape",
        "price-variant",
        "price-missing-kind",
        "price-negative",
        "price-key",
        "booked-zero-shape",
    ],
)
def test_an_unusable_file_is_refused_naming_the_file_and_the_fault(tmp_path: Path, text: str, names: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(config.ConfigError) as refused:
        config.load(path)

    assert str(refused.value).startswith(f"{path}: ")
    assert names in str(refused.value)


def test_field_roots_prices_and_zero_booked_providers_read_into_typed_values(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        "[fields]\nroots = ['/srv/field', '~/work']\n"
        "[prices]\n'go/kimi' = { input = 2, output = 10, cache_read = 0.2, cache_write = 2 }\n"
        "[providers]\nbooked_zero = ['go']\n",
        encoding="utf-8",
    )

    loaded = config.load(path)

    assert loaded is not None
    assert loaded.field_roots == (Path("/srv/field"), Path.home() / "work")
    assert loaded.prices == {"go/kimi": Price(input=2, output=10, cache_read=0.2, cache_write=2)}
    assert loaded.booked_zero == {"go"}


COMMIT = "0123456789abcdef0123456789abcdef01234567"
ARM = f"""\
name = "omh-main"
role = "reviewer"
brief = "blind"

[host]
opencode = "2.5.1"

[omh]
commit = "{COMMIT}"

[limits]
timeout_s = 1800
budget_usd = 40
"""


def write_arm(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "arms" / "arm.toml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_the_example_arm_loads() -> None:
    arm = config.load_arm(Path(__file__).parents[1] / "arms" / "example.toml")

    assert (arm.role, arm.omh, arm.limits) == (
        "reviewer",
        OmhCommit(commit="f9b16b8396041c93a2e19a64a5dc0695506d7346"),
        Limits(timeout_s=1800, budget_usd=40, jobs=4),
    )


def test_an_arm_reads_into_its_typed_values_with_defaults_for_what_it_leaves_out(tmp_path: Path) -> None:
    pinned = ARM + '\n[model]\npin = "provider-a/model-b"\n\n[host.overlay]\nshare = "disabled"\nlimit = [1, 2.5]\n'

    assert config.load_arm(write_arm(tmp_path, pinned)) == Arm(
        name="omh-main",
        role="reviewer",
        brief="blind",
        opencode="2.5.1",
        omh=OmhCommit(commit=COMMIT),
        limits=Limits(timeout_s=1800, budget_usd=40, jobs=1),
        model="provider-a/model-b",
        overlay={"share": "disabled", "limit": [1, 2.5]},
    )


def test_an_arms_omh_options_read_as_the_plugin_entry_passes_them(tmp_path: Path) -> None:
    text = ARM.replace("[limits]", "[omh.options]\nbudgets = { ceilingUSD = 20 }\n\n[limits]")

    assert config.load_arm(write_arm(tmp_path, text)).omh_options == {"budgets": {"ceilingUSD": 20}}


def test_an_arm_with_no_omh_table_runs_opencode_alone(tmp_path: Path) -> None:
    arm = config.load_arm(write_arm(tmp_path, ARM.replace(f'[omh]\ncommit = "{COMMIT}"\n', "")))

    assert (arm.omh, arm.omh_options) == (None, {})


CRITIC = ARM.replace('"reviewer"', '"critic"').replace('"blind"', '"critic-brief"')


def test_a_quest_arm_pins_its_model(tmp_path: Path) -> None:
    quest = ARM.replace('"reviewer"', '"quest"').replace('"blind"', '"ask"')
    assert config.load_arm(write_arm(tmp_path, quest + '[model]\npin = "a/b"\n')).model == "a/b"

    with pytest.raises(config.ConfigError, match="model: a quest's is required"):
        config.load_arm(write_arm(tmp_path, quest))


@pytest.mark.parametrize(
    "omh", ["", '[omh]\nbundle = "dist"\n', f'[omh]\ncommit = "{COMMIT}"\noptions = {{ check = "make" }}\n']
)
def test_a_critic_arm_names_the_omh_commit_that_prints_its_briefs_and_nothing_else(tmp_path: Path, omh: str) -> None:
    assert config.load_arm(write_arm(tmp_path, CRITIC)).omh == OmhCommit(commit=COMMIT)

    with pytest.raises(config.ConfigError, match="omh: a critic's holds one key, commit"):
        config.load_arm(write_arm(tmp_path, CRITIC.replace(f'[omh]\ncommit = "{COMMIT}"\n', omh)))


@pytest.mark.parametrize(
    ("edit", "names"),
    [
        (("[limits]", "price_usd = 3\n\n[limits]"), "price_usd: unknown key"),
        (("[host]", "[host]\nport = 4096"), "host.port: unknown key"),
        (("[limits]", "[omh.extra]\n\n[limits]"), "omh.extra: unknown key (known: commit, bundle, options)"),
        (("budget_usd = 40", "budget_usd = 40\njobz = 2"), "limits.jobz: unknown key"),
        (("[limits]", '[model]\npin = "a/b"\nvariant = "high"\n\n[limits]'), "model.variant: unknown key"),
        (("[limits]", 'bundle = "dist"\n\n[limits]'), "omh: holds both commit and bundle"),
        ((f'commit = "{COMMIT}"', ""), "omh: names no OMH: give commit or bundle, or leave [omh] out"),
        ((f'commit = "{COMMIT}"', 'release = "4.9.0"'), "omh.release: unknown key"),
        ((f'commit = "{COMMIT}"', 'commit = "0123456"'), "omh.commit: '0123456' is not a full commit id"),
        ((f'commit = "{COMMIT}"', 'commit = "main"'), "omh.commit: 'main' is not a full commit id"),
        ((f'commit = "{COMMIT}"', f'commit = "{COMMIT.upper()}"'), "is not a full commit id in lowercase hex"),
        (("budget_usd = 40", ""), "limits.budget_usd: is required"),
        (("budget_usd = 40", "budget_usd = 0"), "limits.budget_usd: must be above 0"),
        (("budget_usd = 40", "budget_usd = 40\njobs = 0"), "limits.jobs: must be 1 or more"),
        (("budget_usd = 40", "budget_usd = 40\nrepeat = 3"), "limits.repeat: unknown key"),
        (("timeout_s = 1800", "timeout_s = inf"), "limits.timeout_s: must be a finite number, not inf"),
        (('role = "reviewer"', 'role = "verifier"'), "role: 'verifier' is not one of reviewer, critic, quest"),
        (
            ('brief = "blind"', 'brief = "terse"'),
            "brief: 'terse' is not one of blind, commit-message, critic-brief, ask",
        ),
        (('brief = "blind"', 'brief = "critic-brief"'), "brief: 'critic-brief' is not the reviewer's"),
        (('name = "omh-main"', 'name = "runs/x"'), "name: 'runs/x' is not a name of letters"),
        (('opencode = "2.5.1"', 'opencode = "v2.5.1"'), "host.opencode: 'v2.5.1' is not a version"),
        (("[limits]", '[model]\npin = "model-b"\n\n[limits]'), "model.pin: 'model-b' is not a provider/model id"),
        (("[omh]", "[host.overlay]\nsince = 2026-01-01\n\n[omh]"), "host.overlay.since: a date has no JSON form"),
        (("[omh]", "[host.overlay]\nplugin = []\n\n[omh]"), "host.overlay.plugin: a host's plugins are built"),
        (("[omh]", "[host.overlay]\nplugins = []\n\n[omh]"), "host.overlay.plugins: a host's plugins are built"),
        (("[limits]", "[omh.options]\nsince = 2026-01-01\n\n[limits]"), "omh.options.since: a date has no JSON"),
        (("[host]", "[host\n"), "not valid TOML"),
    ],
    ids=[
        "key",
        "host-key",
        "omh-key",
        "limits-key",
        "model-key",
        "commit-and-bundle",
        "no-omh",
        "release",
        "short-commit",
        "branch",
        "uppercase-commit",
        "no-budget",
        "zero-budget",
        "zero-jobs",
        "repeat",
        "infinite-timeout",
        "role",
        "brief",
        "another-roles-brief",
        "name",
        "opencode-version",
        "pin",
        "overlay-date",
        "overlay-plugin",
        "overlay-plugins",
        "options-date",
        "toml",
    ],
)
def test_an_unusable_arm_is_refused_naming_the_file_and_the_key(
    tmp_path: Path, edit: tuple[str, str], names: str
) -> None:
    path = write_arm(tmp_path, ARM.replace(*edit, 1))

    with pytest.raises(config.ConfigError) as refused:
        config.load_arm(path)

    assert str(refused.value).startswith(f"{path}: ")
    assert names in str(refused.value)


def test_a_missing_arm_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(config.ConfigError, match="cannot read"):
        config.load_arm(tmp_path / "absent.toml")


def test_an_arm_file_that_is_not_utf8_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "arm.toml"
    path.write_bytes(b'name = "\xff"\n')

    with pytest.raises(config.ConfigError, match="not UTF-8"):
        config.load_arm(path)


def test_a_relative_bundle_is_read_from_the_arm_files_directory(tmp_path: Path) -> None:
    path = write_arm(tmp_path, ARM.replace(f'commit = "{COMMIT}"', 'bundle = "build/dist"'))

    assert config.load_arm(path).omh == OmhBundle(dist=tmp_path / "arms" / "build" / "dist")


def test_a_home_relative_bundle_is_expanded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    path = write_arm(tmp_path, ARM.replace(f'commit = "{COMMIT}"', 'bundle = "~/omh/dist"'))

    assert config.load_arm(path).omh == OmhBundle(dist=tmp_path / "home" / "omh" / "dist")
