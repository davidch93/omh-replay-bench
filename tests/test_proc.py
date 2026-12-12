"""`adapters.proc`: what every child gets, as AGENTS.md states it: a clean environment, stdin closed or fed one text,
its own process group, and a wall-clock bound that kills what the child started too; and for a child left running, a
stop that ends its whole group."""

import contextlib
import json
import os
import signal
import sys
import time
from pathlib import Path

import pytest

from replay_bench.adapters import proc

GONE_WITHIN_S = 10.0


def test_a_child_sees_path_and_only_the_variables_its_caller_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BENCH_PLANTED_SECRET", "x")

    done = proc.run(
        [sys.executable, "-c", "import json, os; print(json.dumps(sorted(os.environ)))"],
        timeout_s=30,
        env={"NAMED": "1"},
    )

    seen = json.loads(done.stdout)
    assert ("PATH" in seen, "NAMED" in seen, "BENCH_PLANTED_SECRET" in seen) == (True, True, False)


def test_a_child_reads_end_of_file_from_stdin() -> None:
    # This process's own stdin holds planted bytes, so a child that inherited it would read them.
    read_end, write_end = os.pipe()
    os.write(write_end, b"planted")
    os.close(write_end)
    saved = os.dup(0)
    try:
        os.dup2(read_end, 0)
        done = proc.run([sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"], timeout_s=30)
    finally:
        os.dup2(saved, 0)
        os.close(saved)
        os.close(read_end)

    assert done.stdout.strip() == "''"


def test_a_child_runs_in_its_own_process_group() -> None:
    done = proc.run([sys.executable, "-c", "import os; print(os.getpgrp())"], timeout_s=30)

    assert int(done.stdout) != os.getpgrp()


def test_a_child_past_its_bound_is_killed_with_what_it_started(tmp_path: Path) -> None:
    # The grandchild holds none of the child's pipes, so nothing but the group kill can end it within its sleep.
    pid_file = tmp_path / "grandchild.pid"
    start_grandchild = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'],"
        " stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(300)\n"
    )

    with pytest.raises(proc.ProcError, match="killed after 2s"):
        proc.run([sys.executable, "-c", start_grandchild], timeout_s=2)

    grandchild = int(pid_file.read_text())
    try:
        assert gone(grandchild)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(grandchild, signal.SIGKILL)


def test_a_program_that_cannot_start_is_refused(tmp_path: Path) -> None:
    with pytest.raises(proc.ProcError, match="cannot start"):
        proc.run([str(tmp_path / "absent")], timeout_s=30)


def test_a_started_child_runs_on_in_its_own_group_writing_to_its_log(tmp_path: Path) -> None:
    log = tmp_path / "child.log"
    pid = proc.start(
        [sys.executable, "-c", "import os, time; print(os.getpgrp(), flush=True); time.sleep(300)"],
        env={},
        cwd=tmp_path,
        log=log,
    )
    try:
        deadline = time.monotonic() + GONE_WITHIN_S
        while not log.read_text() and time.monotonic() < deadline:
            time.sleep(0.05)

        assert int(log.read_text()) == pid
        assert proc.running(pid)
    finally:
        proc.stop(pid, grace_s=GONE_WITHIN_S)


def test_stop_ends_the_child_and_what_it_started(tmp_path: Path) -> None:
    pid_file = tmp_path / "grandchild.pid"
    start_grandchild = (
        "import signal, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))\n"  # exits at once, leaving its child behind
        "time.sleep(300)\n"
    )
    pid = proc.start([sys.executable, "-c", start_grandchild], env={}, cwd=tmp_path, log=tmp_path / "child.log")
    deadline = time.monotonic() + GONE_WITHIN_S
    while not pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    grandchild = int(pid_file.read_text())
    try:
        assert proc.stop(pid, grace_s=GONE_WITHIN_S) is False  # the leader went on SIGTERM

        assert (proc.running(pid), gone(grandchild)) == (False, True)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(grandchild, signal.SIGKILL)


def test_a_child_that_ignores_sigterm_is_killed_after_its_grace(tmp_path: Path) -> None:
    ignores = (
        "import signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "print('ready', flush=True)\n"
        "time.sleep(300)\n"
    )
    log = tmp_path / "child.log"
    pid = proc.start([sys.executable, "-c", ignores], env={}, cwd=tmp_path, log=log)
    deadline = time.monotonic() + GONE_WITHIN_S
    while not log.read_text() and time.monotonic() < deadline:
        time.sleep(0.05)

    assert proc.stop(pid, grace_s=0.5) is True
    assert not proc.running(pid)


def test_stopping_a_child_that_has_exited_but_is_not_yet_reaped_is_not_an_error(tmp_path: Path) -> None:
    # On macOS, signalling a process group whose only member is a zombie fails with EPERM, not ESRCH.
    pid = proc.start([sys.executable, "-c", "pass"], env={}, cwd=tmp_path, log=tmp_path / "child.log")
    os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)  # waits for its exit, and leaves it unreaped

    assert proc.stop(pid, grace_s=GONE_WITHIN_S) is False


def test_the_command_line_of_a_process_is_what_started_it_and_none_once_it_has_gone(tmp_path: Path) -> None:
    pid = proc.start([sys.executable, "-c", "import time; time.sleep(300)"], env={}, cwd=tmp_path, log=tmp_path / "l")

    assert proc.command_line(pid) == f"{sys.executable} -c import time; time.sleep(300)"
    proc.stop(pid, grace_s=GONE_WITHIN_S)
    assert proc.command_line(pid) is None


def gone(pid: int) -> bool:
    """Whether `pid` exits within `GONE_WITHIN_S`: an orphan is reaped by init, not at once."""
    deadline = time.monotonic() + GONE_WITHIN_S
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def stream(
    script: str, tmp_path: Path, *, timeout_s: float = 30, stopped: bool = False, stdin: str | None = None
) -> tuple[proc.Streamed, list[str]]:
    lines: list[str] = []
    streamed = proc.stream(
        [sys.executable, "-c", script],
        timeout_s=timeout_s,
        env={},
        cwd=tmp_path,
        on_line=lines.append,
        stopped=lambda: stopped and bool(lines),
        grace_s=0.5,
        stdin=stdin,
    )
    return streamed, lines


def test_a_streamed_child_hands_over_each_line_and_ends_with_its_exit_code(tmp_path: Path) -> None:
    script = "import sys\nprint('one'); print('two', end='')\nprint('oops', file=sys.stderr)\nsys.exit(4)"

    assert stream(script, tmp_path) == (proc.Streamed("exited", 4, "oops\n"), ["one", "two"])


def test_a_streamed_child_past_its_bound_is_killed_with_what_it_started(tmp_path: Path) -> None:
    pid_file = tmp_path / "grandchild.pid"
    script = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(300)\n"
    )

    streamed, _ = stream(script, tmp_path, timeout_s=2)

    grandchild = int(pid_file.read_text())
    try:
        assert (streamed.ending, streamed.returncode, gone(grandchild)) == ("timeout", None, True)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(grandchild, signal.SIGKILL)


def test_a_streamed_child_its_caller_stops_is_killed_even_when_it_ignores_sigterm(tmp_path: Path) -> None:
    script = "import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\nprint('ready', flush=True)\n"
    script += "time.sleep(300)"
    started = time.monotonic()

    streamed, lines = stream(script, tmp_path, stopped=True)

    assert (streamed.ending, lines) == ("stopped", ["ready"])
    assert time.monotonic() - started < GONE_WITHIN_S


def test_a_streamed_child_that_exits_just_as_its_caller_stops_it_is_stopped_without_error(tmp_path: Path) -> None:
    # Its group then holds only a zombie, which on macOS fails the stop's signals with EPERM, not ESRCH.
    lines: list[str] = []

    def stopped() -> bool:
        if lines:
            os.waitid(os.P_PID, int(lines[0]), os.WEXITED | os.WNOWAIT)  # waits for its exit, and leaves it unreaped
        return bool(lines)

    streamed = proc.stream(
        [sys.executable, "-c", "import os; print(os.getpid())"],
        timeout_s=30,
        env={},
        cwd=tmp_path,
        on_line=lines.append,
        stopped=stopped,
        grace_s=0.5,
    )

    assert streamed == proc.Streamed("stopped", None, "")


def test_a_streamed_child_reads_the_text_it_is_handed_then_end_of_file(tmp_path: Path) -> None:
    script = "import sys\ntext = sys.stdin.read()\nprint(len(text), text[:5], repr(sys.stdin.read()))"

    _, lines = stream(script, tmp_path, stdin="héllo" + "x" * 99_995)

    assert lines == ["100000 héllo ''"]


def test_a_streamed_child_that_answers_before_it_reads_its_input_is_not_deadlocked(tmp_path: Path) -> None:
    # It writes more than a pipe holds before it reads: written before the read began, the input would wait on it.
    script = "import sys\nsys.stdout.write('y' * 1_000_000 + '\\n')\nsys.stdout.flush()\nprint(len(sys.stdin.read()))"

    streamed, lines = stream(script, tmp_path, timeout_s=20, stdin="x" * 1_000_000)

    assert (streamed.ending, lines[-1]) == ("exited", "1000000")


def test_a_streamed_child_with_no_text_handed_reads_end_of_file(tmp_path: Path) -> None:
    _, lines = stream("import sys\nprint(repr(sys.stdin.read()))", tmp_path)

    assert lines == ["''"]
