"""The test command's budget counts its own run, not the wait for a shared resource lock (FN-579). A real lock under
FOREMAN_LOCKS; the test command is a python that takes the lock `gpu` and sleeps holding it."""

import re
import sys
import threading
import time
from collections.abc import Iterator

import pytest
from helpers import PLUGIN, Env

from foreman.services import lock
from foreman.services.delivery import check


@pytest.fixture
def e(env: Env, monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    monkeypatch.setenv("FOREMAN_LOCKS", str(env.tmp / "locks"))
    monkeypatch.setenv("PYTHONPATH", str(PLUGIN))
    env.p.cfg["merge"]["test_timeout_seconds"] = 3
    yield env


def command(run_s: float) -> str:
    """A test command that waits its turn for `gpu`, then runs `sleep run_s` holding it."""
    code = f"from foreman.services import lock; lock.POLL_S = 0.05; lock.Resource('gpu').run('t', 't', ['sleep', '{run_s}'])"
    return f'{sys.executable} -c "{code}"'


def hold(release_after: float | None) -> None:
    """Holds `gpu` from this process; releases it after `release_after` seconds, never when None."""
    r = lock.Resource("gpu")
    slot = r.take(r.enqueue("holder", "holds"))
    assert slot
    if release_after is not None:
        timer = threading.Timer(release_after, r.release, [slot])
        timer.daemon = True
        timer.start()


def test_killed_while_waiting_is_inconclusive(e: Env):
    hold(None)
    e.p.cfg["merge"]["test"] = command(1)
    state, out = check.run_tests(e.p, e.tmp)
    assert state == "inconclusive"
    assert "waiting for a lock" in out


def test_a_slow_run_after_a_short_wait_fails(e: Env):
    hold(1)
    e.p.cfg["merge"]["test"] = command(6)
    state, out = check.run_tests(e.p, e.tmp)
    assert state == "fail"
    assert re.search(r"timed out.*waited \d+s for the lock", out)


def test_a_long_wait_then_a_normal_run_passes(e: Env):
    hold(2)
    e.p.cfg["merge"]["test"] = command(1.5)
    assert check.run_tests(e.p, e.tmp) == ("pass", "")  # 3.5 s in all, over the 3 s budget


def test_a_run_under_the_budget_with_no_lock_passes_and_one_over_it_fails(e: Env):
    e.p.cfg["merge"]["test"] = command(1)
    assert check.run_tests(e.p, e.tmp)[0] == "pass"
    e.p.cfg["merge"]["test"] = command(6)
    assert check.run_tests(e.p, e.tmp)[0] == "fail"


def test_timeout_seconds(env: Env):
    """The key `[merge] test_timeout_seconds` is 900 unless the project sets it."""
    assert env.p.get("merge", "test_timeout_seconds") == 900


def test_a_timeout_ends_the_command_the_lock_holds(e: Env):
    """`foreman lock … run` starts its command in its own session: the timeout must stop the lock with TERM so it stops that command."""
    marker = e.tmp / "late.txt"
    e.p.cfg["merge"]["test_timeout_seconds"] = 1
    code = f"from foreman.services import lock; lock.Resource('gpu').run('t', 't', ['sh', '-c', 'sleep 2; echo late > {marker}'])"
    e.p.cfg["merge"]["test"] = f'{sys.executable} -c "{code}"'
    assert check.run_tests(e.p, e.tmp)[0] == "fail"
    time.sleep(3)
    assert not marker.exists()
