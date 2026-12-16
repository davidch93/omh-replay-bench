"""`bench`'s command tree: `--help` lists every command."""

import pytest

from replay_bench import cli


@pytest.mark.parametrize(
    ("argv", "commands"),
    [
        (["--help"], ["host", "sets", "run", "match", "score", "compare", "guard"]),
        (["host", "--help"], ["up", "check", "down", "list"]),
        (["sets", "--help"], ["import", "list", "check"]),
        (["match", "--help"], ["prep", "grade", "owed", "check", "adjudicate", "import", "apply", "draw", "agree"]),
    ],
    ids=["bench", "host", "sets", "match"],
)
def test_help_lists_every_command(
    argv: list[str], commands: list[str], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # argparse colours its help when FORCE_COLOR or PYTHON_COLORS=1 is set, which splits each name from its indent.
    monkeypatch.setenv("PYTHON_COLORS", "0")
    with pytest.raises(SystemExit) as exited:
        cli.main(argv)

    assert exited.value.code == 0
    listed = capsys.readouterr().out
    assert [command for command in commands if f"    {command} " not in listed] == []


@pytest.mark.parametrize(
    ("argv", "retired"),
    [(["--help"], ["runs"]), (["sets", "--help"], ["oracle-briefs"])],
    ids=["bench", "sets"],
)
def test_help_lists_no_command_retired_with_omh_4_13(
    argv: list[str], retired: list[str], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTHON_COLORS", "0")
    with pytest.raises(SystemExit):
        cli.main(argv)

    listed = capsys.readouterr().out
    assert [command for command in retired if f"    {command} " in listed] == []
