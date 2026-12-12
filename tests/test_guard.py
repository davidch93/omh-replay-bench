"""`bench guard`: each class of field mark refuses a file and names its line; an allow mark with a reason exempts it.

It reads what git records (a symlink's target path, a commit message above git's scissors line), and checks nothing
without a config.
"""

import logging
from pathlib import Path

import pytest

from replay_bench import cli

PLANTED = {
    "home path, macOS": "/Users/alice/notes.md",  # field-guard: allow planted test input
    "home path, Linux": "/home/alice/notes.md",  # field-guard: allow planted test input
    "home directory itself": "/Users/alice",  # field-guard: allow planted test input
    "corpora directory": "~/.local/share/omh-field-corpora/items",  # field-guard: allow planted test input
    "config pattern, any case": "cloned from Acme-Internal",
}
HOME_PATH = PLANTED["home path, macOS"]
SCISSORS_LINE = "# ------------------------ >8 ------------------------"


@pytest.fixture
def xdg_config_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty XDG config home, so no test reads the maintainer's own config."""
    home = tmp_path / "xdg"
    (home / "omh-replay-bench").mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    return home


@pytest.fixture
def configured(xdg_config_home: Path) -> Path:
    config = xdg_config_home / "omh-replay-bench" / "config.toml"
    config.write_text('[guard]\npatterns = ["acme-internal"]\n', encoding="utf-8")
    return config


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "staged.py"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.usefixtures("configured")
@pytest.mark.parametrize("planted", PLANTED.values(), ids=PLANTED.keys())
def test_a_planted_mark_fails_naming_the_file_and_line(
    planted: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write(tmp_path, f"clean = 1\nleak = {planted!r}\n")

    assert cli.main(["guard", str(path)]) == cli.Exit.FOUND
    assert capsys.readouterr().out.startswith(f"{path}:2: ")


@pytest.mark.usefixtures("configured")
@pytest.mark.parametrize("planted", PLANTED.values(), ids=PLANTED.keys())
def test_an_allow_mark_with_a_reason_exempts_its_line(planted: str, tmp_path: Path) -> None:
    path = write(tmp_path, f"leak = {planted!r}  # field-guard: allow a documented example\n")

    assert cli.main(["guard", str(path)]) == cli.Exit.OK


@pytest.mark.usefixtures("configured")
def test_an_allow_mark_without_a_reason_exempts_nothing(tmp_path: Path) -> None:
    path = write(tmp_path, f"leak = {HOME_PATH!r}  # field-guard: allow\n")

    assert cli.main(["guard", str(path)]) == cli.Exit.FOUND


@pytest.mark.usefixtures("configured")
def test_a_clean_file_passes_with_no_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path, "home = '~/.config'\nshape = '/Users/<name>/'\n")

    assert cli.main(["guard", str(path)]) == cli.Exit.OK
    assert capsys.readouterr().out == ""


@pytest.mark.usefixtures("configured")
def test_a_file_that_is_not_utf8_is_still_scanned(tmp_path: Path) -> None:
    path = tmp_path / "store.db"
    path.write_bytes(b"\xff\xfe\x00" + HOME_PATH.encode())

    assert cli.main(["guard", str(path)]) == cli.Exit.FOUND


@pytest.mark.usefixtures("configured")
def test_a_symlink_is_checked_by_the_target_path_git_stores(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    link = tmp_path / "linked.md"
    link.symlink_to(HOME_PATH)  # dangling: following it, as a plain read does, would find no file to scan

    assert cli.main(["guard", str(link)]) == cli.Exit.FOUND
    assert capsys.readouterr().out.startswith(f"{link}:1: home path: ")


@pytest.mark.usefixtures("configured")
@pytest.mark.parametrize(
    ("flags", "expected"),
    [(["--commit-msg"], cli.Exit.OK), ([], cli.Exit.FOUND)],
    ids=["commit message", "staged file"],
)
def test_only_a_commit_message_ends_at_git_scissors_line(flags: list[str], expected: int, tmp_path: Path) -> None:
    # What `git commit -v` writes for a commit that deletes a leaked line: the diff, below the scissors.
    path = write(tmp_path, f"drop the leak\n\n{SCISSORS_LINE}\n-leak = {HOME_PATH!r}\n")

    assert cli.main(["guard", *flags, str(path)]) == expected


@pytest.mark.usefixtures("configured")
def test_a_commit_message_is_scanned_above_the_scissors_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write(tmp_path, f"probed under {HOME_PATH}\n\n{SCISSORS_LINE}\n")

    assert cli.main(["guard", "--commit-msg", str(path)]) == cli.Exit.FOUND
    assert capsys.readouterr().out.startswith(f"{path}:1: ")


def test_without_a_config_even_a_clean_file_is_refused(
    xdg_config_home: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR):
        assert cli.main(["guard", str(write(tmp_path, "clean = 1\n"))]) == cli.Exit.REFUSED
    assert f"no config at {xdg_config_home / 'omh-replay-bench' / 'config.toml'}" in caplog.text


@pytest.mark.usefixtures("configured")
def test_an_unreadable_path_is_a_usage_error(tmp_path: Path) -> None:
    assert cli.main(["guard", str(tmp_path / "missing.py")]) == cli.Exit.USAGE


def test_a_config_it_cannot_use_is_a_usage_error(configured: Path, tmp_path: Path) -> None:
    configured.write_text("[gaurd]\npatterns = []\n", encoding="utf-8")

    assert cli.main(["guard", str(write(tmp_path, "clean = 1\n"))]) == cli.Exit.USAGE
