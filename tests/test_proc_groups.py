"""A command run in its own session is recorded with its process group while it runs; a loop's start kills what a dead loop left."""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from foreman import proc, util

CHILD = "from pathlib import Path; from foreman import proc; proc.run_allowing(['sleep', '30'], lambda: 60, groups=Path({path!r}))"


def alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except OSError:  # gone, or only a zombie of this test (macOS answers PermissionError)
        return False
    return True


def gone(pgid: int, seconds: float = 5.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not alive(pgid):
            return True
        time.sleep(0.05)
    return False


def spawn(command: list[str]) -> subprocess.Popen[bytes]:
    """A command in its own session, reaped as soon as it dies as init reaps a real orphan (a zombie keeps its group signalable on Linux)."""
    p = subprocess.Popen(command, start_new_session=True)
    threading.Thread(target=p.wait, daemon=True).start()
    return p


def leftover(tmp_path: Path, owner: int, started: str | None = None, command: list[str] | None = None) -> tuple[Path, subprocess.Popen[bytes]]:
    """A live group (a command in its own session) and a record of it made by the process `owner`."""
    p = spawn(command or ["sleep", "30"])
    path = tmp_path / "groups.json"
    util.write_json(path, [asdict(proc.Group(p.pid, started if started is not None else proc.started(p.pid), owner))])
    return path, p


def records(path: Path) -> list[dict[str, Any]]:
    return [util.json_object(r) or {} for r in util.json_list(json.loads(path.read_text()))]


def test_a_command_outlives_a_dead_loop_and_the_next_start_kills_it(tmp_path: Path):
    path = tmp_path / "groups.json"
    loop = subprocess.Popen([sys.executable, "-c", CHILD.format(path=str(path))], env={**os.environ, "PYTHONPATH": str(Path(proc.__file__).parent.parent)})
    try:
        for _ in range(100):
            if path.exists() and records(path):
                break
            time.sleep(0.1)
        (row,) = records(path)
        pgid = row["pgid"]
        loop.kill()  # the loop dies: nobody runs run_allowing's `finally`
        loop.wait()
        assert alive(pgid)  # the bug: the command is an orphan
        assert proc.reap(path) == [pgid]
        assert gone(pgid)
        assert records(path) == []
    finally:
        loop.kill()


def test_a_recorded_live_group_from_a_dead_loop_is_killed_on_start(tmp_path: Path):
    path, p = leftover(tmp_path, os.getpid() + 1)
    assert proc.reap(path) == [p.pid]
    p.wait(5)
    assert records(path) == []


def test_a_group_of_the_current_loop_is_not_killed(tmp_path: Path):
    path, p = leftover(tmp_path, os.getpid())
    try:
        assert proc.reap(path) == []
        assert alive(p.pid)
        assert len(records(path)) == 1
    finally:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()


def test_a_stale_record_whose_pid_was_reused_is_not_killed(tmp_path: Path):
    path, p = leftover(tmp_path, os.getpid() + 1, started="Thu Jan  1 00:00:00 1970")
    try:
        assert proc.reap(path) == []
        assert alive(p.pid)
        assert records(path) == []
    finally:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()


def test_a_group_that_ignores_term_is_killed(tmp_path: Path):
    path, p = leftover(tmp_path, os.getpid() + 1, command=["sh", "-c", "trap '' TERM; sleep 30"])
    time.sleep(0.3)  # the trap is set
    assert proc.reap(path, grace=0.5) == [p.pid]
    p.wait(5)


def test_run_allowing_records_the_group_while_it_runs_and_forgets_it(tmp_path: Path):
    path = tmp_path / "groups.json"
    seen: list[list[dict[str, Any]]] = []

    def limit() -> float:
        seen.append(records(path))
        return 60

    assert proc.run_allowing(["sleep", "0.5"], limit, groups=path).code == 0
    (row,) = seen[0]
    assert row["owner"] == os.getpid()
    assert records(path) == []


def test_stop_kills_a_group_that_ignores_term():
    p = spawn(["sh", "-c", "trap '' TERM; sleep 30"])
    time.sleep(0.3)  # the trap is set
    assert (g := proc.group_of(p.pid))
    assert proc.stop(g, grace=0.5)
    assert gone(p.pid)


def test_stop_leaves_a_group_with_another_stamp():
    p = spawn(["sleep", "30"])
    try:
        assert not proc.stop(proc.Group(p.pid, "Thu Jan  1 00:00:00 1970", os.getpid()))
        assert alive(p.pid)
    finally:
        os.killpg(p.pid, signal.SIGKILL)


def test_stop_reaps_its_own_child_without_waiting_the_grace():
    """The caller's own child, not waited for, is a zombie after TERM that keeps its group signalable (Linux): `child` polls it."""
    p = subprocess.Popen(["sleep", "30"], start_new_session=True)
    assert (g := proc.group_of(p.pid))
    t0 = time.monotonic()
    assert proc.stop(g, grace=30, child=p)
    assert time.monotonic() - t0 < 10
    p.wait(timeout=5)


def test_stop_waits_for_the_whole_group_after_the_leader_exits(tmp_path: Path):
    """The leader dies on TERM at once; a member that traps TERM still finishes its cleanup before the KILL."""
    done = tmp_path / "F"
    member = tmp_path / "member.sh"
    member.write_text(f"trap 'sleep 1; touch {done}; exit' TERM\nsleep 30 &\nwait\n")
    p = subprocess.Popen(["sh", "-c", f"sh {member} & wait"], start_new_session=True)
    time.sleep(0.5)
    assert (g := proc.group_of(p.pid))
    assert proc.stop(g, 5, p)
    assert done.exists()
