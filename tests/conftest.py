"""The fixtures: the synthetic documents under `tests/fixtures/`, each file shape the domain parses in a form that
parses clean, synthetic kits in both old kits' layouts, built from them around a real bare clone, and a machine for
`bench match` with a graded kit imported into it. And one that every test takes: no test can reach the real Claude
Code."""

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from support import (
    AMBIGUOUS_HEAD,
    FIXTURES,
    RUNS,
    Kit,
    Load,
    Machine,
    Repo,
    Roots,
    git,
    imported,
    install_claude,
    make_machine,
    write_item,
    write_json,
)


@pytest.fixture(scope="session")
def refusing_claude(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A directory holding a `claude` that refuses to run."""
    directory = tmp_path_factory.mktemp("no-claude")
    script = directory / "claude"
    script.write_text(
        f"#!{sys.executable} -I\nimport sys\nprint('a test ran claude with no fake', file=sys.stderr)\nsys.exit(99)\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return directory


@pytest.fixture(autouse=True)
def no_real_claude(refusing_claude: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real Claude Code would run a model on the maintainer's login, so a `claude` that refuses comes first on
    every test's `PATH`. A test that grades puts its fake before it."""
    monkeypatch.setenv("PATH", f"{refusing_claude}{os.pathsep}{os.environ.get('PATH', os.defpath)}")


@pytest.fixture
def kit(tmp_path: Path, bare_repo: Repo, document: Load) -> Kit:
    path = tmp_path / "kits" / "verifier-replay"
    shutil.copytree(bare_repo.path, path / "repos" / "widgets.git")
    return Kit(path, bare_repo, document)


@pytest.fixture
def document() -> Load:
    """Load a fixture by file name. Each call returns a fresh copy, so a test may plant a fault in it."""

    def load(name: str) -> dict[str, Any]:
        return json.loads((FIXTURES / name).read_text(encoding="utf-8"))

    return load


@pytest.fixture(scope="session")
def bare_repo(tmp_path_factory: pytest.TempPathFactory) -> Repo:
    """Built once and only ever copied, never changed."""
    root = tmp_path_factory.mktemp("repo")
    work = root / "work"
    git("init", "-q", "-b", "main", str(work))
    oids: list[str] = []
    for text in ("base\n", "head\n"):
        (work / "a.txt").write_text(text, encoding="utf-8")
        git("-C", str(work), "add", "a.txt")
        git("-C", str(work), "commit", "-q", "-m", text.strip())
        oids.append(git("-C", str(work), "rev-parse", "HEAD"))
    git("clone", "-q", "--bare", str(work), str(root / "widgets.git"))
    return Repo(root / "widgets.git", base=oids[0], head=oids[1])


@pytest.fixture
def first_kit(tmp_path: Path, bare_repo: Repo, document: Load) -> Path:
    """A `verifier-replay` kit: one labelled item whose ambiguous D2 the maintainer called `drop`, one item never
    labelled, the clone the labelled item names and one no item names."""
    kit = tmp_path / "kits" / "verifier-replay"
    item = document("item.first-set.json") | {"pre_review_head": bare_repo.head}
    item["fetch"]["base"] = bare_repo.base
    write_item(kit / "items" / "widgets-12", item, document("labels.json"))
    (kit / "items" / "widgets-12" / "field-judges.json").write_text("{}", encoding="utf-8")
    write_json(kit / "items" / "widgets-13" / "item.json", item | {"key": "widgets-13"})
    shutil.copytree(bare_repo.path, kit / "repos" / "widgets.git")
    (kit / "repos" / "unused.git").mkdir()
    ambiguous = "| widgets-12 | D2 | false-claim | low | introduced | The claim. | Maybe. | drop |\n"
    (kit / "ambiguous.md").write_text(AMBIGUOUS_HEAD + ambiguous, encoding="utf-8")
    return kit


@pytest.fixture
def second_kit(tmp_path: Path, bare_repo: Repo, document: Load) -> Path:
    """A `2590-replay` kit, whose one item is labelled in the read beside it. Its four defects fall in four buckets
    under a maintainer-only policy: strict, lenient-only, pre-existing, and excluded-fixer (fixed only by OMH QA)."""
    kits = tmp_path / "kits"
    item = document("item.second-set.json") | {"pre_review_head": bare_repo.head}
    item["fetch"]["base"] = bare_repo.base
    write_json(kits / "2590-replay" / "items" / "widgets-31" / "item.json", item)

    labels = document("labels.json") | {"key": "widgets-31"}
    maintainer, qa = labels["commits"][0], labels["commits"][0] | {"oid": "2" * 40, "source": "omh-qa"}
    labels["commits"] = [maintainer, qa]
    first = labels["defects"][0]
    labels["defects"] = [
        first,
        first | {"id": "D2", "ambiguous": True},
        first | {"id": "D3", "origin": "pre-existing"},
        first | {"id": "D4", "fixed_by": [qa["oid"][:12]]},
    ]
    read = kits / "2503-w3" / "read"
    write_item(read / "items" / "widgets-31", item | {"note": "the read's own item, not the replay's"}, labels)
    shutil.copytree(bare_repo.path, read / "repos" / "widgets.git")
    return kits / "2590-replay"


@pytest.fixture
def data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data root named by a config of this test's own."""
    root = tmp_path / "data"
    config = tmp_path / "xdg" / "omh-replay-bench" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text(f"[roots]\ndata = {json.dumps(str(root))}\n", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return root


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    """A machine for the host commands, with every XDG home inside the test's own directory, so no default the config
    leaves out can reach the maintainer's live OpenCode store or caches."""
    for variable, directory in [
        ("XDG_CONFIG_HOME", "xdg-config"),
        ("XDG_DATA_HOME", "xdg-data"),
        ("XDG_CACHE_HOME", "xdg-cache"),
        ("XDG_STATE_HOME", "xdg-state"),
    ]:
        monkeypatch.setenv(variable, str(tmp_path / directory))
    return make_machine(tmp_path)


@pytest.fixture
def roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Roots:
    state = tmp_path / "state"
    found = Roots(data=tmp_path / "data", keys=state / "keys", match=state / "match", fake=tmp_path / "fake-bin")
    config = tmp_path / "xdg" / "omh-replay-bench" / "config.toml"
    config.parent.mkdir(parents=True)
    lines = ["[roots]", *(f"{name} = {json.dumps(str(getattr(found, name)))}" for name in ("data", "keys", "match"))]
    config.write_text("\n".join([*lines, "[guard]", "patterns = []"]) + "\n", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    install_claude(found.fake)
    monkeypatch.setenv("PATH", f"{found.fake}{os.pathsep}{os.environ['PATH']}")
    return found


@pytest.fixture
def graded(kit: Kit, roots: Roots) -> Kit:
    """Set `first`, with item `widgets-1` labelled D1 and D2 and `widgets-2` labelled D1, and runs `alpha-run` and
    `beta-run` on it, each holding two findings per item, imported with their kit grades as round `kit`."""
    kit.item("widgets-1", [kit.defect("D1"), kit.defect("D2")])
    kit.item("widgets-2", [kit.defect("D1")])
    for run in RUNS:
        kit.reply(run, "widgets-1", {"D1": "hit", "D2": "miss"})
        kit.reply(run, "widgets-2", {"D1": "hit"})
    imported(kit)
    return kit
