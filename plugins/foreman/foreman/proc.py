"""The one place fm runs other programs (git, gh, claude, a test command). Generic: it knows nothing about any of them.
`run` waits and returns a `Result` (`run_allowing`: with a time limit a callback may raise). A program that is missing or too slow is a `ProcError`
with a clear message, never a bare OSError; a non-zero exit is not an error here: callers read `Result.code`.
`env`, when given, is the whole environment of the child (callers add to `os.environ` themselves)."""

import contextlib
import json
import os
import signal
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

POLL_S = 0.2


@dataclass(frozen=True)
class Result:
    code: int
    out: str
    err: str


class ProcError(Exception):
    """The program did not run to the end: it does not exist, cannot start, or ran past its time limit."""

    def __init__(self, message: str, timed_out: bool = False) -> None:
        super().__init__(message)
        self.timed_out = timed_out


def _name(args: Sequence[str]) -> str:
    return " ".join(args[:3])


def run(args: Sequence[str], *, cwd: Path | None = None, timeout: float = 60, env: Mapping[str, str] | None = None, input: str | None = None) -> Result:
    return run_allowing(args, lambda: timeout, cwd=cwd, env=env, input=input)


def run_allowing(
    args: Sequence[str], limit: Callable[[], float], *, cwd: Path | None = None, env: Mapping[str, str] | None = None, input: str | None = None
) -> Result:
    """`run` whose time limit is `limit()` seconds, read again every POLL_S: a caller that knows time the program spent waiting
    for something else raises it. The program runs in its own session; past the limit its whole group is killed."""
    try:
        p = subprocess.Popen(
            list(args),
            cwd=cwd,
            env=None if env is None else dict(env),
            stdin=subprocess.PIPE if input is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except OSError as e:
        raise ProcError(f"{_name(args)}: could not start: {e.strerror or e}") from e
    with p:  # leaving it closes the pipes (a killed program's are not read) and waits for the program
        t0, stdin = time.monotonic(), input
        try:
            while True:
                try:
                    out, err = p.communicate(stdin, timeout=POLL_S)
                    return Result(p.returncode, out, err)
                except subprocess.TimeoutExpired:
                    stdin = None
                    if time.monotonic() - t0 > (seconds := limit()):
                        raise ProcError(f"{_name(args)}: timed out after {seconds:g}s", timed_out=True) from None
        finally:  # past the limit, or the caller interrupted, or `limit` raised: the group goes, as with subprocess.run
            if p.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(p.pid, signal.SIGKILL)


def run_json(args: Sequence[str], *, cwd: Path | None = None, timeout: float = 60, env: Mapping[str, str] | None = None, input: str | None = None) -> object:
    """`run`, then the standard output as JSON; ProcError when it is not JSON. The exit code is not checked."""
    r = run(args, cwd=cwd, timeout=timeout, env=env, input=input)
    try:
        return json.loads(r.out)
    except ValueError:
        raise ProcError(f"{_name(args)}: output is not JSON: {(r.out or r.err).strip()[:200]!r}") from None
