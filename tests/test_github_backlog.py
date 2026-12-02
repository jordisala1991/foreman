"""The backlog on GitHub, reads (providers/github/backlog.py, issues.py, api.py) against a fake gh: list and show print every
field, the ids, the closed tasks, one read per pass, the caps, the rate limit's stop; a project without `[backlog]` keeps
its file."""

import json
import time
from datetime import date, timedelta

import pytest
from fakegh import FakeGh, board_env, passed
from helpers import Env, fm

from foreman import proc, util
from foreman.core.project.backlog_table import Board
from foreman.core.tasks.backlog import BacklogError
from foreman.providers import registry
from foreman.providers.backlogfile import BacklogFile
from foreman.providers.github.api import Api
from foreman.providers.github.issues import read_open
from foreman.providers.github.types import RateLimited
from foreman.steps import metrics
from foreman.ui.panel import views


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeGh:
    f = FakeGh()
    monkeypatch.setattr(proc, "run", f)
    return f


def test_list_and_show_print_each_field(fake: FakeGh):
    e = board_env()
    fake.add(10, title="the parent", fields={"Status": "Ready"})
    fake.add(11, title="done blocker", state="CLOSED", reason="COMPLETED", closed="2026-11-20T10:00:00Z", fields={"Status": "Done"})
    fake.add(12, title="open blocker", fields={"Status": "Backlog"})
    fields: dict[str, str | int] = {"Status": "Ready", "Priority": "high", "Model": "opus", "Effort": "xhigh", "Task type": "bug", "Blocked": "waiting on X"}
    fake.add(20, title="the task", body="## Goal\ng\n## Acceptance criteria\n- c1\n- c2\n## Detail\nd", parent=10, blockers=[11, 12], fields=fields)
    line = next(ln for ln in fm(e.home, "list").splitlines() if ln.startswith("TY-20 "))
    assert line == (
        f"{'TY-20':8} {'ready':12} {'bug':10} {'':14}   the task  [priority: high]  [model: opus, effort: xhigh]  [parent: TY-10]"
        "  [blocked: waiting on X]  [waits for TY-12]"
    )
    shown = json.loads(fm(e.home, "show", "TY-20"))
    assert {k: shown[k] for k in ("title", "status", "priority", "model", "effort", "type", "parent", "blocked_by", "blocked", "waiting_for")} == {
        "title": "the task",
        "status": "ready",
        "priority": "high",
        "model": "opus",
        "effort": "xhigh",
        "type": "bug",
        "parent": "TY-10",
        "blocked_by": ["TY-11", "TY-12"],
        "blocked": "waiting on X",
        "waiting_for": ["TY-12"],
    }
    assert shown["acceptance"] == {"goal": "g", "criteria": "c1\nc2"} and shown["detail"] == "d"


def test_ids(fake: FakeGh):
    e = board_env()
    util.write_json(e.home / "legacy-ids.json", {"TY-140": 272})
    fake.add(272, title="migrated", fields={"Status": "Backlog"})
    fake.add(301, title="new", fields={"Status": "Triage"})
    fake.prs |= {100, 302}
    fake.add(305, title="closed by hand", state="CLOSED", reason="COMPLETED", closed="2026-11-20T10:00:00Z")
    fake.add(306, title="no card", carded=False)
    old = BacklogFile(e.p)
    old.add("an old closed one", criteria="c")
    old.update("TY-1", id="TY-100", status="done", closed="2026-01-01")
    assert [ln.split()[0] for ln in fm(e.home, "list").splitlines()] == ["TY-140", "TY-301"]
    assert json.loads(fm(e.home, "show", "TY-140"))["title"] == "migrated"
    passed(e)
    assert views.task(e.p, "TY-140")["task"]["title"] == "migrated"
    assert json.loads(fm(e.home, "show", "TY-100"))["title"] == "an old closed one"
    assert json.loads(fm(e.home, "show", "TY-305"))["status"] == "done"
    for tid, why in [
        ("TY-302", "no task TY-302: #302 is a pull request"),
        ("TY-272", "no task TY-272: #272 is TY-140"),
        ("TY-306", "no task TY-306: #306 is not on the Board"),
        ("TY-5000", "no task TY-5000: there is no #5000"),
        ("FN-1", "no task FN-1"),
    ]:
        with pytest.raises(SystemExit, match=f"^foreman: {why}$"):
            fm(e.home, "show", tid)


def test_closed_tasks_from_the_old_file_and_closed_json(fake: FakeGh):
    e = board_env()
    fake.add(301, title="open", fields={"Status": "Backlog"})
    old = BacklogFile(e.p)
    for title in ("done today", "done long ago"):
        old.set_status(old.add(title, criteria="c"), "done")
    old.update("TY-2", closed=(date.today() - timedelta(days=30)).isoformat())
    task = {
        "id": "TY-290",
        "title": "closed by fm",
        "status": "done",
        "detail": "",
        "priority": "none",
        "created": util.now(),
        "closed": date.today().isoformat(),
    }
    util.write_json(e.p.state / "closed.json", [task])
    passed(e)
    assert [t["id"] for t in views.state(e.p)["tasks"]] == ["TY-301", "TY-1", "TY-290"]
    assert {r["id"] for r in metrics.per_task(e.p) if r["status"] == "done"} == {"TY-1", "TY-2", "TY-290"}


def test_a_pass_reads_once(fake: FakeGh):
    e = board_env()
    fake.add(301, fields={"Status": "Backlog"})
    with registry.tick_scope(e.p):
        for _ in range(3):
            registry.backlog(e.p).load()
    assert fake.reads == 1


def _numbers(e: Env) -> list[int]:
    return [i.number for i in read_open(Api(e.p.state / "x.json"), Board("o/r", "o", 1)).issues]


def test_120_open_issues_read_in_3_pages_in_order(fake: FakeGh):
    e = board_env()
    for n in range(1, 121):
        fake.add(n, fields={"Status": "Backlog"})
    assert _numbers(e) == list(range(1, 121))
    assert fake.reads == 3


def test_empty_repo_reads_nothing(fake: FakeGh):
    e = board_env()
    assert _numbers(e) == []
    assert fake.reads == 1


def test_exactly_50_open_issues_is_one_page(fake: FakeGh):
    e = board_env()
    for n in range(1, 51):
        fake.add(n, fields={"Status": "Backlog"})
    assert _numbers(e) == list(range(1, 51))
    assert fake.reads == 1
    fake.reads = 0
    fake.add(51, fields={"Status": "Backlog"})
    assert _numbers(e) == list(range(1, 52))
    assert fake.reads == 2


def test_labels_and_blockers_past_their_first_page_are_all_read(fake: FakeGh):
    e = board_env()
    for n in range(1, 46):
        fake.add(n, fields={"Status": "Backlog"})
    names = [f"l{n}" for n in range(24)] + ["needs-owner"]
    fake.add(301, fields={"Status": "Backlog"}, labels=names, blockers=list(range(1, 46)))
    fake.reads = 0
    got = next(i for i in read_open(Api(e.p.state / "x.json"), Board("o/r", "o", 1)).issues if i.number == 301)
    assert list(got.labels) == names
    assert [b.number for b in got.blockers] == list(range(1, 46))
    assert fake.reads == 3


def test_foreman_list_shows_every_task_over_two_pages(fake: FakeGh):
    e = board_env()
    for n in range(1, 71):
        fake.add(n, fields={"Status": "Backlog"})
    assert [ln.split()[0] for ln in fm(e.home, "list").splitlines()] == [f"TY-{n}" for n in range(1, 71)]
    assert fake.reads == 2


def test_rate_limit_stops_calls_until_the_reset(fake: FakeGh):
    e = board_env()
    fake.add(301, fields={"Status": "Backlog"})
    fake.limited = True
    b = registry.backlog(e.p)
    with pytest.raises(RateLimited, match="no call until"):
        b.load()
    assert [c[:2] for c in fake.calls] == [["api", "graphql"], ["api", "rate_limit"]]
    for _ in range(2):
        with pytest.raises(RateLimited):
            b.load()
    assert len(fake.calls) == 2
    with pytest.raises(SystemExit, match="foreman: GitHub's rate limit is spent: no call until"):
        fm(e.home, "list")
    assert len(fake.calls) == 2
    util.write_json(e.p.state / "github-rate-limit.json", {"reset": int(time.time()) - 1})
    fake.limited = False
    assert [t["id"] for t in b.load()["tasks"]] == ["TY-301"]


def test_without_backlog_the_file():
    e = Env()
    assert isinstance(registry.backlog(e.p), BacklogFile)
    tid = registry.backlog(e.p).add("t", criteria="c")
    assert registry.backlog(e.p).find(tid)["title"] == "t"


def test_no_closed_at_no_closed_date(fake: FakeGh):
    e = board_env()
    fake.add(5, title="dragged to Done", fields={"Status": "Done"})
    fake.add(6, title="closed, no date", state="CLOSED", reason="COMPLETED", fields={"Status": "Done"})
    util.write_json(e.home / "legacy-ids.json", {})
    passed(e)
    assert [t["id"] for t in views.state(e.p)["tasks"]] == []  # an open issue at a closed Status is not a recent closed task
    assert "closed" not in json.loads(fm(e.home, "show", "TY-6"))


def test_load_and_find_agree_on_an_old_closed_id(fake: FakeGh):
    e = board_env()
    fake.add(100, title="new open", fields={"Status": "Backlog"})
    old = BacklogFile(e.p)
    old.add("old closed", criteria="c")
    old.update("TY-1", id="TY-100", status="done", closed=date.today().isoformat())
    assert [(t["id"], t["title"]) for t in registry.backlog(e.p).load()["tasks"]] == [("TY-100", "old closed")]
    assert registry.backlog(e.p).find("TY-100")["title"] == "old closed"


@pytest.mark.parametrize("raw", [[{"title": "x"}], {"a": 1}, "junk"])
def test_a_malformed_closed_json_is_refused(fake: FakeGh, raw: object):
    e = board_env()
    util.write_json(e.p.state / "closed.json", raw)
    with pytest.raises(BacklogError, match="closed.json"):
        registry.backlog(e.p).load()
