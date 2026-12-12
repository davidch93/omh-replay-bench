"""The one place this tool starts, signals or asks about a process.

Every child gets an argv list, never a shell; an environment of `PATH` plus only what its caller names, so no
credential or config variable of the maintainer's shell reaches it; stdin closed, or for `stream` fed the one text its
caller hands it and then closed; and its own process group, so
stopping it stops whatever it started too. A child `run` or `stream` waits for has a wall-clock bound, and `stream`
hands over its output line by line as it comes and ends when its caller says stop. A child `start` leaves running,
such as a host's server, outlives this process and is stopped by `stop`, from this process or a later one.
"""

import contextlib
import os
import selectors
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Literal

INHERITED = ("PATH",)
"""The only variables a child inherits, so a bare program name resolves as it does in the maintainer's shell."""

PS_TIMEOUT_S = 10.0
POLL_S = 0.05
STREAM_POLL_S = 0.2
"""How long `stream` waits for output before it asks again whether to stop."""
READ_BYTES = 65536
STDERR_TAIL = 4000
"""How much of a streamed child's stderr is kept: its end, where an error is."""

_started: dict[int, subprocess.Popen[bytes]] = {}
"""The children `start` left running from this process, so `stop` can reap them: an exited child nobody reaps stays a
zombie, which still answers a signal of 0 as if it ran."""


class ProcError(Exception):
    """A child that could not start, or that ran past its bound and was killed with its process group."""


@dataclass(frozen=True, slots=True)
class Completed:
    """A child that exited, with its exit code and its output decoded as UTF-8 (an invalid byte becomes U+FFFD)."""

    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str


def run(
    argv: Sequence[str], *, timeout_s: float, env: Mapping[str, str] | None = None, cwd: Path | None = None
) -> Completed:
    """Run `argv` to completion and return how it exited; a non-zero exit is the caller's to read.

    Raises:
        ProcError: the program cannot be started, or it ran past `timeout_s`.
    """
    child_env = _child_env(env)
    try:
        child = subprocess.Popen(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=child_env,
            cwd=cwd,
            start_new_session=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as error:
        raise ProcError(f"{argv[0]}: cannot start: {error.strerror or error}") from error
    try:
        stdout, stderr = child.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        _signal_group(child.pid, signal.SIGKILL)
        child.communicate()
        raise ProcError(f"{argv[0]}: killed after {timeout_s:g}s") from None
    except BaseException:
        # An interrupt while waiting must not leave the child, or anything it started, running on.
        _signal_group(child.pid, signal.SIGKILL)
        child.wait()
        raise
    return Completed(argv=tuple(argv), returncode=child.returncode, stdout=stdout, stderr=stderr)


@dataclass(frozen=True, slots=True)
class Streamed:
    """A child `stream` waited for: whether it exited by itself, ran past its bound or was stopped; its exit code where
    it exited by itself; and the end of its stderr, decoded as UTF-8 (an invalid byte becomes U+FFFD)."""

    ending: Literal["exited", "timeout", "stopped"]
    returncode: int | None
    stderr: str


def stream(
    argv: Sequence[str],
    *,
    timeout_s: float,
    env: Mapping[str, str],
    cwd: Path,
    on_line: Callable[[str], None],
    stopped: Callable[[], bool],
    grace_s: float,
    stdin: str | None = None,
) -> Streamed:
    """Run `argv`, handing each line of its stdout to `on_line` as it comes, until it exits, runs past `timeout_s`, or
    `stopped` returns true, which it is asked at least every `STREAM_POLL_S`. A child that did not exit by itself has
    its process group stopped as `stop` stops one, with `grace_s` between SIGTERM and SIGKILL. `stdin`, where given, is
    written to the child's stdin as UTF-8 while its output is read, and stdin is then closed.

    Raises:
        ProcError: the program cannot be started. Whatever `on_line` raises is raised too, once the group is stopped.
    """
    try:
        child = subprocess.Popen(
            list(argv),
            stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_child_env(env),
            cwd=cwd,
            start_new_session=True,
        )
    except OSError as error:
        raise ProcError(f"{argv[0]}: cannot start: {error.strerror or error}") from error
    if stdin is not None and child.stdin is not None:
        # Written beside the read, not before it: a child that answers before it has read all of its input would
        # otherwise fill its stdout pipe while this process waits on its stdin.
        threading.Thread(target=_feed, args=(child.stdin, stdin.encode()), daemon=True).start()
    try:
        ending, stderr = _pump(child, time.monotonic() + timeout_s, on_line, stopped)
    except BaseException:
        _end_group(child, grace_s)
        raise
    finally:
        for pipe in (child.stdout, child.stderr):
            if pipe is not None:
                pipe.close()
    if ending != "exited":
        _end_group(child, grace_s)
    _signal_group(child.pid, signal.SIGKILL)  # anything it started and left behind
    return Streamed(ending, child.returncode if ending == "exited" else None, stderr.decode("utf-8", "replace"))


def _feed(pipe: BinaryIO, data: bytes) -> None:
    with contextlib.suppress(OSError):  # the child exited, or closed its stdin, before it read all of it
        pipe.write(data)
    with contextlib.suppress(OSError):
        pipe.close()


def _pump(
    child: subprocess.Popen[bytes], deadline: float, on_line: Callable[[str], None], stopped: Callable[[], bool]
) -> tuple[Literal["exited", "timeout", "stopped"], bytes]:
    """Read `child`'s output until it ends one way or another. A child that has exited ends the read once no output is
    left to read, though something it started may hold its pipes open."""
    stdout, stderr = child.stdout, child.stderr
    assert stdout is not None and stderr is not None  # both are pipes, as `stream` opened them
    pending, tail = b"", b""
    with selectors.DefaultSelector() as selector:
        selector.register(stdout, selectors.EVENT_READ)
        selector.register(stderr, selectors.EVENT_READ)
        while selector.get_map():
            if stopped():
                return "stopped", tail
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "timeout", tail
            ready = selector.select(min(STREAM_POLL_S, remaining))
            if not ready and child.poll() is not None:
                break
            for key, _ in ready:
                chunk = os.read(key.fd, READ_BYTES)
                if not chunk:
                    selector.unregister(key.fileobj)
                elif key.fileobj is stdout:
                    *lines, pending = (pending + chunk).split(b"\n")
                    for line in lines:
                        on_line(line.decode("utf-8", "replace"))
                else:
                    tail = (tail + chunk)[-STDERR_TAIL:]
    if pending:
        on_line(pending.decode("utf-8", "replace"))
    try:
        child.wait(timeout=max(deadline - time.monotonic(), 0))
    except subprocess.TimeoutExpired:
        return "timeout", tail
    return "exited", tail


def _end_group(child: subprocess.Popen[bytes], grace_s: float) -> None:
    _signal_group(child.pid, signal.SIGTERM)
    with contextlib.suppress(subprocess.TimeoutExpired):  # the SIGKILL below ends it
        child.wait(timeout=grace_s)
    _signal_group(child.pid, signal.SIGKILL)
    child.wait()


def start(argv: Sequence[str], *, env: Mapping[str, str], cwd: Path, log: Path) -> int:
    """Start `argv` and leave it running, its stdout and stderr appended to `log`, and return its process id, which is
    also its process group's.

    Raises:
        ProcError: the program cannot be started.
    """
    try:
        with log.open("ab") as output:
            child = subprocess.Popen(
                list(argv),
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                env=_child_env(env),
                cwd=cwd,
                start_new_session=True,
            )
    except OSError as error:
        raise ProcError(f"{argv[0]}: cannot start: {error.strerror or error}") from error
    _started[child.pid] = child
    return child.pid


def running(pid: int) -> bool:
    """Whether process `pid` is running: false once it has exited, reaped or not."""
    if (child := _started.get(pid)) is not None:
        return child.poll() is None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it runs, as another user
    return True


def command_line(pid: int) -> str | None:
    """The command line process `pid` runs, as `ps` prints it; None when no such process runs.

    Raises:
        ProcError: `ps` cannot be started, or did not answer within its bound.
    """
    if not running(pid):
        return None
    done = run(["ps", "-ww", "-o", "command=", "-p", str(pid)], timeout_s=PS_TIMEOUT_S)
    if done.returncode != 0:
        return None  # it exited between the two questions
    return done.stdout.strip() or None


def stop(pid: int, *, grace_s: float) -> bool:
    """Stop the process group led by `pid`: SIGTERM, then SIGKILL to whatever is left once the leader has exited or
    `grace_s` has passed. Returns whether the leader had to be killed. A group whose members have all exited, reaped
    or not, is not an error."""
    _signal_group(pid, signal.SIGTERM)
    killed = not _wait_gone(pid, grace_s)
    _signal_group(pid, signal.SIGKILL)  # the leader's own children, which a SIGTERM to it may leave running
    if killed:
        _wait_gone(pid, grace_s)
    _started.pop(pid, None)
    return killed


def _child_env(env: Mapping[str, str] | None) -> dict[str, str]:
    return {name: os.environ[name] for name in INHERITED if name in os.environ} | dict(env or {})


def _signal_group(pid: int, signum: signal.Signals) -> None:
    """Send `signum` to the process group led by `pid`; a group with nothing left to signal is not an error. Such a
    group raises ESRCH once it is empty, and on macOS EPERM while its members have all exited but are not yet reaped,
    such as a grandchild orphaned to launchd. EPERM also means a live member this user may not signal, which this tool
    could not stop either way."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signum)


def _wait_gone(pid: int, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while running(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_S)
    return True
