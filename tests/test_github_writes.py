"""The backlog on GitHub, writes (providers/github/backlog.py, apply.py, writes.py, files.py) against a fake gh: every
command's write lands on the Board and is read back, a write that did not stick names the field, a close sets its reason
with the Status, the rate limit, the calls per operation, the backlog lock, and the drags the pass finds."""

import fcntl
import time
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

import pytest
from fakegh import FakeGh
from helpers import Env, fm

from foreman import util
from foreman.core.tasks.backlog import BacklogError, get
from foreman.providers import registry
from foreman.providers.backlog import Backlog
from foreman.providers.github.types import RateLimited
from foreman.steps import talk

CRITERIA = "## Acceptance criteria\n- c"
TAIL = "FAIL a.test.ts\n\x1b[31m✗ expects 1\x1b[39m\n\x1b[2m2 failed\x1b[22m"  # a vitest tail with colour codes
CLEANED = "FAIL a.test.ts\n✗ expects 1\n2 failed"


@pytest.fixture
def e() -> Env:
    """A project on a Board that `foreman backlog setup` made fm's; the counters start after it."""
    return Env()


def state(e: Env, name: str, default: Any = None) -> Any:
    return util.read_json(e.p.state / name, default)


LIMIT = "gh: API rate limit already exceeded for user ID 1."  # the gh text a stop logs when it is written


def errors(e: Env) -> list[str]:
    return [x["error"] for x in util.read_jsonl(e.p.state / "errors.jsonl")]


def tick(e: Env) -> None:
    """A tick's first load: the pass."""
    with registry.tick_scope(e.p):
        registry.backlog(e.p).load()


def test_add_files_every_field(fake_gh: FakeGh, e: Env):
    fake_gh.add(10, title="the parent", fields={"Status": "Ready"})
    fake_gh.add(12, title="a blocker", fields={"Status": "Backlog"})
    b = registry.backlog(e.p)
    f: dict[str, Any] = {"goal": "g", "detail": "d", "priority": "high", "model": "opus", "effort": "high", "type": "bug", "source": "s:1"}
    tid = b.add("t", criteria="c1\nc2", parent="TY-10", blocked_by=["TY-12"], **f)
    assert tid == "TY-13"
    s = fake_gh.issues[13]
    assert s.body == "## Goal\ng\n\n## Acceptance criteria\n- c1\n- c2\n\n## Detail\nd"
    assert s.fields == {"Status": "Backlog", "Priority": "high", "Model": "opus", "Effort": "high", "Task type": "bug", "Source": "s:1"}
    assert (s.carded, s.parent, s.blockers) == (True, 10, [12])
    t = get(b.load(), tid)
    shown = {k: v for k, v in f.items() if k != "goal"}
    assert {k: t[k] for k in (*shown, "status", "parent", "blocked_by")} == {**shown, "status": "backlog", "parent": "TY-10", "blocked_by": ["TY-12"]}
    assert t["acceptance"] == {"goal": "g", "criteria": "c1\nc2"}
    assert b.add("again", criteria="c", source="s:1") == "" and 14 not in fake_gh.issues
    assert fake_gh.issues[int(b.add("no criteria").removeprefix("TY-"))].fields == {"Status": "Triage"}


def test_a_filing_cut_short_leaves_an_error_line(fake_gh: FakeGh, e: Env):
    fake_gh.hook = lambda op: setattr(fake_gh, "limited", op == "Card")
    with pytest.raises(RateLimited):
        registry.backlog(e.p).add("t", criteria="c")
    assert len(errors(e)) == 2 and errors(e)[0] == LIMIT and errors(e)[1].startswith("#1 was filed but not finished: close it by hand (")


def test_go(fake_gh: FakeGh, e: Env):
    fake_gh.add(5, body=CRITERIA, fields={"Status": "Triage", "Blocked": "x"})
    fake_gh.add(6, fields={"Status": "Triage"})
    fm(e.home, "go", "TY-5")
    assert fake_gh.issues[5].fields == {"Status": "Backlog"}
    with pytest.raises(SystemExit, match="^foreman: TY-6: define its acceptance criteria with the owner first$"):
        fm(e.home, "go", "TY-6")
    assert fake_gh.issues[6].fields == {"Status": "Triage"}


def test_edit_drops_the_plan(fake_gh: FakeGh, e: Env):
    fake_gh.add(5, body=CRITERIA, fields={"Status": "Ready"})
    util.write_json(e.p.state / "runs.json", {"TY-5": {"plan_file": "/p.md", "worktree": "w"}})
    fm(e.home, "edit", "TY-5", "--criteria", "x")
    assert fake_gh.issues[5].fields == {"Status": "Backlog"} and fake_gh.issues[5].body == "## Acceptance criteria\n- x"
    assert state(e, "runs.json") == {"TY-5": {"worktree": "w"}}


def test_ready_and_done(fake_gh: FakeGh, e: Env, monkeypatch: pytest.MonkeyPatch):
    fake_gh.add(5, body=CRITERIA + "\n\n## Detail\nold", fields={"Status": "Refining"})
    monkeypatch.setenv("FOREMAN_TASK", "TY-5")
    plan = e.tmp / "plan.md"
    plan.write_text("the plan")
    fm(e.home, "ready", "--plan", str(plan), "--detail", "d")
    assert fake_gh.issues[5].fields == {"Status": "Ready"} and fake_gh.issues[5].body.endswith("## Detail\nold\n\nd")
    assert state(e, "runs.json")["TY-5"]["plan_file"] == str(plan.resolve())
    fm(e.home, "done", "--summary", "s")
    assert fake_gh.issues[5].fields == {"Status": "In review"}
    assert state(e, "runs.json")["TY-5"]["report"]["summary"] == "s"


def test_cancel(fake_gh: FakeGh, e: Env):
    fake_gh.add(5, fields={"Status": "Backlog"})
    fm(e.home, "cancel", "TY-5")
    s = fake_gh.issues[5]
    assert (s.state, s.reason, s.fields["Status"]) == ("CLOSED", "NOT_PLANNED", "Canceled")
    assert [(t["id"], t["status"]) for t in state(e, "closed.json")] == [("TY-5", "canceled")]


def test_block_and_unblock(fake_gh: FakeGh, e: Env, monkeypatch: pytest.MonkeyPatch):
    fake_gh.add(5, fields={"Status": "In progress"})
    monkeypatch.setenv("FOREMAN_TASK", "TY-5")
    fm(e.home, "block", "why")
    assert fake_gh.issues[5].fields == {"Status": "In progress", "Blocked": "why"}
    monkeypatch.delenv("FOREMAN_TASK")
    fm(e.home, "unblock", "TY-5")
    assert fake_gh.issues[5].fields == {"Status": "In progress"}


def test_ask_and_answer_put_the_label_on_and_off(fake_gh: FakeGh, e: Env, monkeypatch: pytest.MonkeyPatch):
    fake_gh.add(5, fields={"Status": "In progress"})
    monkeypatch.setenv("FOREMAN_TASK", "TY-5")
    fm(e.home, "ask", "q1")
    fm(e.home, "ask", "q2")
    assert fake_gh.issues[5].labels == ["needs-owner"]
    assert [q["id"] for q in state(e, "questions.json")["decisions"]] == ["TY-5 Q1", "TY-5 Q2"]
    monkeypatch.delenv("FOREMAN_TASK")
    fm(e.home, "answer", "TY-5 Q1", "a")
    assert fake_gh.issues[5].labels == ["needs-owner"]  # Q2 is still open
    fm(e.home, "answer", "TY-5 Q2", "b")
    assert fake_gh.issues[5].labels == []
    assert [q["id"] for q in state(e, "questions.json")["decisions_resolved"]] == ["TY-5 Q1", "TY-5 Q2"]


def test_sub_issue_and_blocker_writes(fake_gh: FakeGh, e: Env):
    fake_gh.add(5, body=CRITERIA, fields={"Status": "Backlog"})
    for n in (10, 12, 13):
        fake_gh.add(n, fields={"Status": "Backlog"})
    fake_gh.add(11, state="CLOSED", reason="COMPLETED", closed="2026-11-20T10:00:00Z", fields={"Status": "Done"})
    registry.backlog(e.p).update("TY-5", parent="TY-10")
    assert fake_gh.issues[5].parent == 10
    fm(e.home, "edit", "TY-5", "--blocked-by", "TY-12")
    assert fake_gh.issues[5].blockers == [12]
    fm(e.home, "edit", "TY-5", "--blocked-by", "TY-13")
    assert fake_gh.issues[5].blockers == [13]
    registry.backlog(e.p).update("TY-5", blocked_by=["TY-13", "TY-11"])  # a closed blocker: looked up by number
    assert fake_gh.issues[5].blockers == [13, 11]


UNDONE = " after 4 reads; the write was undone, nothing of the edit was stored"


def rejected(e: Env) -> list[dict[str, Any]]:
    """The R messages of TY-5: a reject's note for its agent."""
    resolved: list[dict[str, Any]] = state(e, "questions.json", {"decisions_resolved": []})["decisions_resolved"]
    return [q for q in resolved if q["id"].startswith("TY-5 R")]


def test_a_stale_read_back_is_retried(fake_gh: FakeGh, e: Env):
    fake_gh.add(5, body=CRITERIA, fields={"Status": "In review"})
    fake_gh.lag = 2  # GitHub answers the old Status twice after the write
    talk.return_to_agent(e.p, "TY-5", "rejection", "needs work")
    assert fake_gh.issues[5].fields["Status"] == "In progress"
    t = get(registry.backlog(e.p).load(), "TY-5")
    assert (t["status"], t["rework"], t["review_for"], t["review_from"]) == ("in progress", 1, "reject", 0)
    assert [q["answer"] for q in rejected(e)] == ["needs work"]


@pytest.mark.parametrize("how", ["stale", "dropped"])
def test_a_read_back_that_stays_old_leaves_no_half_state(fake_gh: FakeGh, e: Env, how: str):
    fake_gh.add(5, body=CRITERIA, fields={"Status": "In review"})
    tick(e)
    if how == "stale":
        fake_gh.lag = 10  # the write landed, every read answers the old Status
    else:
        fake_gh.drop = {"Status"}
    with pytest.raises(BacklogError, match=f"^TY-5: Status did not stick: wrote 'In progress', read back 'In review'{UNDONE}$"):
        talk.return_to_agent(e.p, "TY-5", "rejection", "needs work")
    assert fake_gh.issues[5].fields["Status"] == "In review"
    t = get(registry.backlog(e.p).load(), "TY-5")
    assert (t["status"], "rework" in t, "review_for" in t, rejected(e)) == ("in review", False, False, [])
    assert state(e, "backlog-snapshot.json")["statuses"]["TY-5"] == "in review"
    fake_gh.lag, fake_gh.drop = 0, set()
    talk.return_to_agent(e.p, "TY-5", "rejection", "needs work")  # the same command, run again
    t = get(registry.backlog(e.p).load(), "TY-5")
    assert (t["status"], t["rework"], [q["answer"] for q in rejected(e)]) == ("in progress", 1, ["needs work"])


def test_a_close_that_reads_back_old_keeps_the_close_and_its_local_keys(fake_gh: FakeGh, e: Env):
    fake_gh.add(5, body=CRITERIA, fields={"Status": "In review"})
    fake_gh.lag = 10
    tail = "after 4 reads; the close and the task's local keys were kept, its questions and the rest of the edit were not stored"
    with pytest.raises(BacklogError, match=f"^TY-5: Status did not stick: wrote 'Done', read back 'In review' {tail}$"):
        registry.backlog(e.p).set_status("TY-5", "done", commit="abc")
    assert (fake_gh.issues[5].fields["Status"], state(e, "runs.json")) == ("Done", {"TY-5": {"commit": "abc"}})


def test_a_write_that_did_not_stick(fake_gh: FakeGh, e: Env):
    fake_gh.add(5, fields={"Status": "Backlog"})
    b = registry.backlog(e.p)
    fake_gh.drop = {"Priority"}
    with pytest.raises(BacklogError, match=f"^TY-5: Priority did not stick: wrote 'high', read back None{UNDONE}$"):
        b.update("TY-5", priority="high")
    fake_gh.drop = {"Status"}
    with pytest.raises(BacklogError, match=f"^TY-5: Status did not stick: wrote 'Ready', read back 'Backlog'{UNDONE}$"):
        b.set_status("TY-5", "ready")
    fake_gh.drop = {"Blocked"}  # the text is cleaned before the write; a value that still did not stick is named
    with pytest.raises(BacklogError, match=f"^TY-5: Blocked did not stick: wrote 'waits', read back None{UNDONE}$"):
        b.update("TY-5", blocked="\x1b[31mwaits\x1b[0m")


def test_a_task_with_terminal_colours_files_and_reads_back(fake_gh: FakeGh, e: Env):
    b = registry.backlog(e.p)
    tid = b.add("t", criteria="c", detail=TAIL)
    assert fake_gh.issues[int(tid.removeprefix("TY-"))].body == "## Acceptance criteria\n- c\n\n## Detail\n" + CLEANED
    assert get(b.load(), tid)["detail"] == CLEANED


def test_an_edit_with_terminal_colours_reads_back(fake_gh: FakeGh, e: Env):
    fake_gh.add(5, body=CRITERIA, fields={"Status": "Backlog"})
    b = registry.backlog(e.p)
    b.update("TY-5", detail=TAIL, blocked="\x1b[31mwaits\x1b[0m")
    assert fake_gh.issues[5].body.endswith("## Detail\n" + CLEANED)
    assert fake_gh.issues[5].fields["Blocked"] == "waits"


@pytest.mark.parametrize(
    ("status", "reason", "column"), [("done", "COMPLETED", "Done"), ("canceled", "NOT_PLANNED", "Canceled"), ("duplicate", "DUPLICATE", "Duplicate")]
)
def test_close_reasons(fake_gh: FakeGh, e: Env, status: str, reason: str, column: str):
    fake_gh.add(5, fields={"Status": "In review"})
    b = registry.backlog(e.p)
    b.set_status("TY-5", status, result="r")
    assert fake_gh.closes == [(5, reason, column)]  # the reason and the Status in one request
    [kept] = state(e, "closed.json")
    datetime.strptime(kept["created"], "%Y-%m-%d %H:%M:%S")
    assert (kept["id"], kept["status"], kept["closed"], "result" in kept) == ("TY-5", status, date.today().isoformat(), False)
    t = get(b.load(), "TY-5")
    assert (t["status"], t["result"]) == (status, "r")


def test_a_write_over_the_rate_limit_waits_for_the_reset(fake_gh: FakeGh, e: Env):
    fake_gh.add(5, fields={"Status": "Backlog"})
    with registry.tick_scope(e.p):
        b = registry.backlog(e.p)
        b.load()
        fake_gh.limited, n = True, fake_gh.graphql
        for _ in range(2):
            with pytest.raises(RateLimited, match="no call until"):
                b.set_status("TY-5", "done", commit="abc")
        assert fake_gh.graphql == n + 1  # the first write's request, then none until the reset
        assert state(e, "runs.json") is None and state(e, "closed.json") is None
        util.write_json(e.p.state / "github-rate-limit.json", {"reset": int(time.time()) - 1})
        fake_gh.limited = False
        b.set_status("TY-5", "ready")
    assert fake_gh.issues[5].fields == {"Status": "Ready"}


def calls(fake_gh: FakeGh, write: Callable[[], object]) -> int:
    n = fake_gh.graphql
    write()
    return fake_gh.graphql - n


def test_calls_per_operation(fake_gh: FakeGh, e: Env):
    """Each port write beside DESIGN's table («Reads and writes per pass»): a command's write makes one call more, the
    read that finds the ids the table assumes known (the body edit's row already counts it); a tick's write, from the
    pass's read, makes the table's."""
    fake_gh.add(5, body=CRITERIA, fields={"Status": "Backlog"})
    for n in (10, 12):
        fake_gh.add(n, fields={"Status": "Backlog"})

    def b() -> Backlog:  # a fresh backlog per write, as each command makes one
        return registry.backlog(e.p)

    table = {
        "add": (4, lambda: b().add("t", criteria="c")),
        "add with links": (4, lambda: b().add("u", criteria="c", parent="TY-10", blocked_by=["TY-12"])),
        "set_status": (2, lambda: b().set_status("TY-5", "ready")),
        "blocked": (2, lambda: b().update("TY-5", blocked="x")),
        "ask": (2, lambda: b().ask("TY-5", "a", "q")),
        "answer": (2, lambda: b().answer("TY-5 Q1", "a")),
        "detail": (3, lambda: b().update("TY-5", detail="d")),
        "parent": (2, lambda: b().update("TY-5", parent="TY-10")),
        "blocked_by": (2, lambda: b().update("TY-5", blocked_by=["TY-12"])),
        "done": (2, lambda: b().set_status("TY-5", "done")),
    }
    seen = {op: calls(fake_gh, write) for op, (_, write) in table.items()}
    assert seen == {op: want if op == "detail" else want + 1 for op, (want, _) in table.items()}  # the edit of a body counts its fresh read
    fake_gh.add(6, fields={"Status": "Backlog"})
    with registry.tick_scope(e.p):
        assert calls(fake_gh, lambda: b().load()) == 1  # the pass
        assert calls(fake_gh, lambda: b().set_status("TY-6", "ready")) == 2
        assert calls(fake_gh, lambda: b().update("TY-6", retry_count=1)) == 0
    with registry.tick_scope(e.p):
        assert calls(fake_gh, lambda: b().load()) == 1  # an idle pass


def test_writes_and_the_pass_hold_the_lock(fake_gh: FakeGh, e: Env):
    fake_gh.add(5, body=CRITERIA, fields={"Status": "Backlog"})
    seen: list[str] = []

    def held(op: str) -> None:
        with open(str(e.p.state / "backlog.lock"), "a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                seen.append(op)
                return
            fcntl.flock(f, fcntl.LOCK_UN)
            seen.append(f"{op} unlocked")

    fake_gh.hook = held
    with registry.tick_scope(e.p):
        b = registry.backlog(e.p)
        b.load()
        b.set_status("TY-5", "ready")
        with b.edit():
            held("edit")
        b.add("x", criteria="c")
    registry.backlog(e.p).update("TY-5", blocked="y")
    assert seen == ["Open", "Fields", "Issue", "edit", "Open", "File", "Card", "Fields", "Issue", "Open", "Fields", "Issue"]


def test_the_first_pass_detects_no_drag(fake_gh: FakeGh, e: Env):
    fake_gh.add(1, fields={"Status": "Backlog"})
    tick(e)
    assert state(e, "backlog-snapshot.json") == {"statuses": {"TY-1": "backlog"}}
    assert not (e.p.state / "errors.jsonl").exists() and fake_gh.mutations == 0


def test_a_drag_triage_to_backlog_is_a_go(fake_gh: FakeGh, e: Env):
    fake_gh.add(1, body=CRITERIA, fields={"Status": "Triage", "Blocked": "x"})
    fake_gh.add(2, fields={"Status": "Triage"})
    tick(e)
    assert fake_gh.mutations == 0
    fake_gh.issues[1].fields["Status"] = fake_gh.issues[2].fields["Status"] = "Backlog"
    tick(e)
    assert fake_gh.issues[1].fields == {"Status": "Backlog"}  # let in, its block cleared
    events = [x["text"] for x in util.read_jsonl(e.p.state / "events.jsonl") if x["task"] == "TY-1"]
    assert events == ["→ backlog: let in by the owner (dragged on the Board)"]
    assert fake_gh.issues[2].fields == {"Status": "Triage"}
    assert errors(e) == ["TY-2: dragged triage → backlog on the Board but define its acceptance criteria with the owner first; moved back to triage"]
    assert state(e, "backlog-snapshot.json") == {"statuses": {"TY-1": "backlog", "TY-2": "triage"}}


def test_a_drag_to_backlog_forgets_the_counts(fake_gh: FakeGh, e: Env):
    fake_gh.add(1, body=CRITERIA, fields={"Status": "Triage", "Blocked": "x"})
    tick(e)
    registry.backlog(e.p).update("TY-1", retry_count=2, pr_count=2, check_retry_count=2)
    fake_gh.issues[1].fields["Status"] = "Backlog"
    tick(e)
    i = get(registry.backlog(e.p).load(), "TY-1")
    assert [i.get(k) for k in ("retry_count", "pr_count", "check_retry_count")] == [0, 0, 0]


def test_any_other_drag_is_an_error_and_moved_back(fake_gh: FakeGh, e: Env):
    fake_gh.add(3, fields={"Status": "Ready"})
    fake_gh.add(4, fields={"Status": "Ready"})
    tick(e)
    fake_gh.issues[3].fields["Status"], fake_gh.issues[4].fields["Status"] = "In progress", "Done"
    tick(e)
    assert errors(e) == [
        "TY-3: dragged ready → in progress on the Board; moved back to ready",
        "TY-4: dragged ready → done on the Board; moved back to ready",
    ]
    assert [(fake_gh.issues[n].fields["Status"], fake_gh.issues[n].state) for n in (3, 4)] == [("Ready", "OPEN")] * 2
    registry.backlog(e.p).set_status("TY-3", "in progress")  # a move through the port is no drag
    tick(e)
    assert len(errors(e)) == 2 and fake_gh.issues[3].fields["Status"] == "In progress"


def test_a_write_after_a_drag_keeps_the_drag_for_the_pass(fake_gh: FakeGh, e: Env):
    fake_gh.add(3, fields={"Status": "Ready"})
    tick(e)
    fake_gh.issues[3].fields["Status"] = "In progress"
    registry.backlog(e.p).update("TY-3", blocked="why")
    tick(e)
    assert errors(e) == ["TY-3: dragged ready → in progress on the Board; moved back to ready"]
    assert fake_gh.issues[3].fields == {"Status": "Ready", "Blocked": "why"}


def test_a_close_whose_read_back_fails_is_kept(fake_gh: FakeGh, e: Env):
    fake_gh.add(5, fields={"Status": "In review"})
    fake_gh.hook = lambda op: setattr(fake_gh, "limited", fake_gh.limited or op == "Fields")
    b = registry.backlog(e.p)
    with pytest.raises(RateLimited):
        b.set_status("TY-5", "done", commit="abc")
    assert fake_gh.issues[5].state == "CLOSED"
    assert [(t["id"], t["status"]) for t in state(e, "closed.json")] == [("TY-5", "done")]
    util.write_json(e.p.state / "github-rate-limit.json", {"reset": int(time.time()) - 1})
    fake_gh.limited = False
    t = get(b.load(), "TY-5")
    assert (t["status"], t["commit"]) == ("done", "abc")


def test_an_answer_on_a_closed_task(fake_gh: FakeGh, e: Env):
    fake_gh.add(5, fields={"Status": "In progress"})
    b = registry.backlog(e.p)
    qid = b.ask("TY-5", "a", "q")
    b.set_status("TY-5", "canceled")
    n = fake_gh.mutations
    b.answer(qid, "late")
    assert fake_gh.mutations == n and [q["id"] for q in state(e, "questions.json")["decisions_resolved"]] == [qid]


def test_a_status_whose_read_back_fails_is_no_drag(fake_gh: FakeGh, e: Env):
    fake_gh.add(3, body=CRITERIA, fields={"Status": "Backlog"})
    tick(e)
    fake_gh.hook = lambda op: setattr(fake_gh, "limited", fake_gh.limited or op == "Fields")
    with pytest.raises(RateLimited):
        registry.backlog(e.p).set_status("TY-3", "ready")
    assert state(e, "backlog-snapshot.json") == {"statuses": {"TY-3": "ready"}}
    util.write_json(e.p.state / "github-rate-limit.json", {"reset": int(time.time()) - 1})
    fake_gh.limited = False
    tick(e)
    assert errors(e) == [LIMIT] and fake_gh.issues[3].fields == {"Status": "Ready"}


def test_an_ask_on_a_closed_task_is_refused(fake_gh: FakeGh, e: Env):
    fake_gh.add(5, fields={"Status": "In progress"})
    b = registry.backlog(e.p)
    b.set_status("TY-5", "canceled")
    with pytest.raises(BacklogError, match="^TY-5 is canceled: fm changes no closed task on the Board$"):
        b.ask("TY-5", "a", "q")
    assert state(e, "questions.json") is None


def test_a_second_ask_on_a_closed_task_is_refused(fake_gh: FakeGh, e: Env):
    fake_gh.add(5, fields={"Status": "In progress"})
    b = registry.backlog(e.p)
    b.ask("TY-5", "a", "q1")
    b.set_status("TY-5", "canceled")
    with pytest.raises(BacklogError, match="^TY-5 is canceled: fm changes no closed task on the Board$"):
        b.ask("TY-5", "a", "q2")
    assert [q["id"] for q in state(e, "questions.json")["decisions"]] == ["TY-5 Q1"]
