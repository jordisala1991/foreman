"""The one place fm runs other programs (git, gh, claude, a test command). Generic: it knows nothing about any of them.
`run` waits and returns a `Result` (`run_allowing`: with a time limit a callback may raise, no input). A program that is missing or too slow is a `ProcError`
with a clear message, never a bare OSError; a non-zero exit is not an error here: callers read `Result.code`.
`env`, when given, is the whole environment of the child (callers add to `os.environ` themselves).
A command run in its own session can outlive the process that started it (a killed loop): `run_allowing` with `groups` records its process
group there while it runs, and `reap` kills the groups a dead process left."""

import contextlib
import json
import os
import signal
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from . import util

POLL_S = 0.2
REAP_GRACE_S = 5.0  # how long `reap` lets a group answer TERM before KILL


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
    p = _spawn(args, cwd, env, input)
    with p:  # leaving it closes the pipes (a killed program's are not read) and waits for the program
        return _wait(p, args, lambda: timeout, input)


@dataclass(frozen=True)
class Group:
    """A process group a process started in its own session: its id, the leader's `ps` start stamp and the starting process's pid."""

    pgid: int
    started: str
    owner: int


def started(pid: int) -> str:
    """The `ps` start stamp of a process; "" when it is gone."""
    return run(["ps", "-o", "lstart=", "-p", str(pid)]).out.strip()


def group_of(pgid: int) -> Group | None:
    """The group `pgid` the current process started, with its leader's stamp; None when it is already gone."""
    stamp = started(pgid)
    return Group(pgid, stamp, os.getpid()) if stamp else None


def group_from(row: object) -> Group | None:
    """A recorded group read back; None when the row does not parse as one."""
    r = util.json_object(row) or {}
    pgid, stamp, owner = r.get("pgid"), r.get("started"), r.get("owner")
    return Group(pgid, stamp, owner) if util.is_whole(pgid) and isinstance(stamp, str) and util.is_whole(owner) else None


def _rows(rows: list[object]) -> list[Group]:
    """The records that parse as a Group; a row that does not is dropped."""
    return [g for row in rows if (g := group_from(row))]


def _alive(pgid: int) -> bool:
    """A group that can be signalled. One that only has zombies (macOS) or belongs to another user answers PermissionError: not ours to kill."""
    try:
        os.killpg(pgid, 0)
    except OSError:
        return False
    return True


def reap(groups: Path, grace: float = REAP_GRACE_S) -> list[int]:
    """Kills the groups recorded in `groups` by another process that are still the recorded ones (alive, and the leader's start stamp
    equal: a pid reused by an unrelated process is not touched): TERM, then KILL after `grace` seconds. Returns the groups killed.
    Every record of another process is dropped; the caller's own stay."""
    killed: list[int] = []
    with util.locked_json(groups, []) as data:
        mine: list[Group] = []
        for g in _rows(data):
            if g.owner == os.getpid():
                mine.append(g)
            elif stop(g, grace):
                killed.append(g.pgid)
        data[:] = [asdict(g) for g in mine]
    return killed


def stop(g: Group, grace: float = REAP_GRACE_S, child: subprocess.Popen[str] | subprocess.Popen[bytes] | None = None) -> bool:
    """Kills `g` if it is still the recorded group (alive, and the leader's start stamp equal: a reused pid is not touched): TERM,
    then KILL after `grace` seconds. It waits for the whole group, not only its leader: a member (`foreman lock … run`) stops its own
    command on TERM before the KILL. `child`, the leader when the caller started it and has not waited for it, is polled meanwhile:
    its zombie would keep the group signalable for the whole grace. True when it was the recorded group."""
    if not (_alive(g.pgid) and started(g.pgid) == g.started):
        return False
    with contextlib.suppress(OSError):
        os.killpg(g.pgid, signal.SIGTERM)
    end = time.monotonic() + grace
    while _alive(g.pgid) and time.monotonic() < end:
        if child:
            child.poll()
        time.sleep(0.1)
    with contextlib.suppress(OSError):
        os.killpg(g.pgid, signal.SIGKILL)
    return True


def _spawn(args: Sequence[str], cwd: Path | None, env: Mapping[str, str] | None, input: str | None) -> subprocess.Popen[str]:
    """The program in its own session."""
    try:
        return subprocess.Popen(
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


def _wait(p: subprocess.Popen[str], args: Sequence[str], limit: Callable[[], float], input: str | None) -> Result:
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
        if p.poll() is None and (g := group_of(p.pid)):
            stop(g, REAP_GRACE_S, p)


def run_allowing(
    args: Sequence[str], limit: Callable[[], float], *, cwd: Path | None = None, env: Mapping[str, str] | None = None, groups: Path | None = None
) -> Result:
    """`run` whose time limit is `limit()` seconds, read again every POLL_S: a caller that knows time the program spent waiting
    for something else raises it. The program runs in its own session; past the limit its whole group gets TERM, then KILL after
    `REAP_GRACE_S`. With `groups`, the group is recorded there (a `Group`) while the program runs."""
    p = _spawn(args, cwd, env, None)
    with p:  # leaving it closes the pipes (a killed program's are not read) and waits for the program
        mine = _record(groups, p.pid)
        try:
            return _wait(p, args, limit, None)
        finally:
            if mine and groups:
                with util.locked_json(groups, []) as data:
                    data[:] = [asdict(g) for g in _rows(data) if g != mine]


def _record(groups: Path | None, pgid: int) -> Group | None:
    g = group_of(pgid) if groups else None
    if not groups or not g:
        return None
    with util.locked_json(groups, []) as data:
        data[:] = [*(asdict(x) for x in _rows(data)), asdict(g)]
    return g


def run_json(args: Sequence[str], *, cwd: Path | None = None, timeout: float = 60, env: Mapping[str, str] | None = None, input: str | None = None) -> object:
    """`run`, then the standard output as JSON; ProcError when it is not JSON. The exit code is not checked."""
    r = run(args, cwd=cwd, timeout=timeout, env=env, input=input)
    try:
        return json.loads(r.out)
    except ValueError:
        raise ProcError(f"{_name(args)}: output is not JSON: {(r.out or r.err).strip()[:200]!r}") from None
