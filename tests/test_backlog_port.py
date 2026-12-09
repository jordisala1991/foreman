"""The backlog port (providers/backlog.py): the panel reads through it, the guard finds a task's local keys, and a tick
loads the backlog once."""

from typing import Any

from fakegh import FakeGh
from helpers import Env

from foreman.core.project.config import Project
from foreman.core.tasks import backlog
from foreman.core.tasks.backlog import Local
from foreman.loop import tick
from foreman.providers import registry
from foreman.ui.panel import views


class Stub:
    def __init__(self, p: Project) -> None:
        self.p = p

    def load(self) -> backlog.Data:
        return {**backlog.empty(), "tasks": [{"id": "TY-9", "title": "t", "status": "backlog", "detail": "", "priority": "none"}]}


def test_the_panel_reads_through_the_port(monkeypatch: Any):
    e = Env()
    monkeypatch.setattr(registry, "backlog", Stub)  # the Board stays empty
    assert [t["id"] for t in views.state(e.p)["tasks"]] == ["TY-9"]


def test_the_local_keys_of_a_task():
    e = Env()
    b = registry.backlog(e.p)
    tid = b.add("t", criteria="c")
    b.update(tid, worktree="/w/ty-1", branch="foreman/ty-1")
    assert b.local(tid) == Local("/w/ty-1", "foreman/ty-1")
    assert b.local("TY-99") is None


def test_a_tick_loads_the_backlog_once(fake_gh: FakeGh):
    e = Env(slots=2)
    b = registry.backlog(e.p)
    b.add("vague idea", criteria="c")
    b.add("clear one", status="ready", criteria="tests pass")
    b.add("another", status="ready", criteria="x")
    b.add("a finding", status="triage")
    ops: list[str] = []
    fake_gh.hook = ops.append
    tick.tick(e.p)
    assert fake_gh.mutations > 0  # the tick launched the two ready tasks
    assert ops.count("Open") == 1  # each write reads its task back; every load is the one read of the Board


def test_outside_a_tick_every_load_reads(fake_gh: FakeGh):
    e = Env()
    registry.backlog(e.p).load()
    registry.backlog(e.p).load()
    assert fake_gh.graphql == 2


def test_an_edit_in_a_tick_is_seen_by_the_next_load(fake_gh: FakeGh):
    e = Env()
    tid = registry.backlog(e.p).add("t", criteria="c")
    with registry.tick_scope(e.p):
        assert backlog.get(registry.backlog(e.p).load(), tid)["status"] == "backlog"
        registry.backlog(e.p).set_status(tid, "ready")
        assert backlog.get(registry.backlog(e.p).load(), tid)["status"] == "ready"
    fake_gh.issues[int(tid.removeprefix("TY-"))].fields["Status"] = "In progress"  # moved on the Board
    assert backlog.get(registry.backlog(e.p).load(), tid)["status"] == "in progress"


def test_a_reload_in_a_tick_sees_another_process(fake_gh: FakeGh):
    e = Env()
    tid = registry.backlog(e.p).add("t", criteria="c")
    with registry.tick_scope(e.p):
        registry.backlog(e.p).load()
        fake_gh.issues[int(tid.removeprefix("TY-"))].fields["Status"] = "In progress"  # another process: the owner on the Board
        assert backlog.get(registry.backlog(e.p).load(), tid)["status"] == "backlog"
        assert backlog.get(registry.backlog(e.p).reload(), tid)["status"] == "in progress"
        assert backlog.get(registry.backlog(e.p).load(), tid)["status"] == "in progress"
