"""`domain/` imports nothing outside itself and the standard library, so it can hold no I/O a layer below brings in."""

import ast
import sys
from pathlib import Path

import pytest

DOMAIN = Path(__file__).parents[1] / "src" / "replay_bench" / "domain"


def outside_imports(source: str) -> list[str]:
    """Every module `source` imports from outside `replay_bench.domain` and the standard library."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        match node:
            case ast.Import(names=names):
                found += [alias.name for alias in names if not _inside(alias.name)]
            case ast.ImportFrom(level=0, module=module) if not _inside(module or ""):
                found.append(module or "")
            case ast.ImportFrom(level=level, module=module) if level > 1:
                found.append("." * level + (module or ""))  # a relative import above domain/ itself
    return found


def _inside(module: str) -> bool:
    return module.split(".")[0] in sys.stdlib_module_names or module.split(".")[:2] == ["replay_bench", "domain"]


@pytest.mark.parametrize("module", sorted(DOMAIN.glob("*.py")), ids=lambda path: path.name)
def test_a_domain_module_imports_only_the_domain_and_the_stdlib(module: Path) -> None:
    assert outside_imports(module.read_text(encoding="utf-8")) == []


def test_the_walk_names_each_import_that_leaves_the_domain() -> None:
    source = "\n".join(
        [
            "import json, jsonschema",
            "from pathlib import PurePath",
            "from replay_bench import config",
            "from replay_bench.adapters.proc import run",
            "from replay_bench.domain import model",
            "from replay_bench.domain.model import Item",
            "from . import checks",
            "from .. import cli",
            "def lazy():",
            "    import urllib.request, replay_bench.cli",
        ]
    )

    assert outside_imports(source) == [
        "jsonschema",
        "replay_bench",
        "replay_bench.adapters.proc",
        "..",
        "replay_bench.cli",
    ]
