"""The merged check (FN-113): an accepted branch merges only if the test command passes on it merged with main as main
is at that moment. One test per row of the task's table. A and B each pass alone and fail together (the FN-99/101
shape): A adds a.py, B adds b.py, and the test command fails when both are there."""

import json
import tempfile
import threading
from pathlib import Path
from unittest import mock

import pytest
from helpers import Env, fm, git
from test_failing import fix
from test_review_rules import commit, events, take_note

from foreman import util
from foreman.loop import queue, tick
from foreman.providers import ChangeState, local, registry
from foreman.services.delivery import check, merge, mergecheck
from foreman.services.delivery.git import DeliveryError
from foreman.steps.health import main_tests

TOGETHER_FAIL = "test ! -e a.py -o ! -e b.py"


class TestMerged:
    def env(self, cmd: str = TOGETHER_FAIL, autonomy: str = "manual") -> Env:
        """An Env whose test command also writes, outside the repo, the name of the worktree of each run."""
        self.log = Path(tempfile.mkdtemp(prefix="fmlog-")) / "runs"
        self.log.write_text("")
        return Env(test=f"basename $PWD >> {self.log}; {cmd}" if cmd else "", autonomy=autonomy, slots=4)

    def runs(self) -> int:
        """The task runs: branch alone or merged (health's runs on main are not counted)."""
        return sum(1 for ln in self.log.read_text().splitlines() if ln != "main")

    def deliver(self, e: Env, files: dict[str, str]) -> list[str]:
        """One task per file, launched together (so each branch starts from the same main), committed, delivered and
        reviewed; a last tick checks them."""
        tids = [registry.backlog(e.p).add(f"x {name}", status="ready", criteria="y") for name in files]
        tick.tick(e.p)
        for tid, (name, text) in zip(tids, files.items(), strict=True):
            commit(e.task(tid)["worktree"], name, text)
        for tid in tids:
            registry.backlog(e.p).set_status(tid, "in review", report={"summary": "s", "confused": ""})
        for tid in tids:
            e.review(tid)
        tick.tick(e.p)
        return tids

    def main(self, e: Env) -> str:
        return git(e.repo, "rev-parse", "main").strip()

    def test_passes_alone_and_merged_merges(self):
        e = self.env("true")
        (tid,) = self.deliver(e, {"a.py": "a\n"})
        assert json.loads(fm(e.home, "show", tid))["checked_on"] == "branch alone"
        mergecheck.merged_check(e.p, tid)
        assert self.runs() == 2
        assert json.loads(fm(e.home, "show", tid))["checked_on"] == "merged with main " + self.main(e)[:9]
        commit(str(e.repo), "other.py", "o\n")  # main moved after a pass: checked again
        merge.accept(e.p, tid)
        moved = self.main(e)
        tick.tick(e.p)
        assert self.runs() == 3
        i = e.task(tid)
        assert (i["status"], i["check"]["merged_with"]) == ("done", moved)

    def test_an_inconclusive_run_stores_nothing(self, monkeypatch: pytest.MonkeyPatch):
        """A run killed while it waited for a lock is no verdict: the stored check stays, and the next tick runs it again."""
        e = self.env("true")
        (tid,) = self.deliver(e, {"a.py": "a\n"})
        stored = e.task(tid)["check"]
        monkeypatch.setattr(check, "tests_at", mock.Mock(return_value=(check.INCONCLUSIVE, "waiting")))
        mergecheck.merged_check(e.p, tid)
        assert check.check(e.p, tid) == stored
        assert e.task(tid)["check"] == stored
        assert "inconclusive" in events(e, tid)[-1]

    def test_autonomy_path_checks_merged_too(self):
        e = self.env(autonomy="low")
        a, b = self.deliver(e, {"a.py": "a\n", "b.py": "b\n"})
        tick.tick(e.p)
        assert e.task(a)["status"] == "done"
        i = e.task(b)
        assert (i["status"], i["failures"]) == ("in progress", 1)
        assert i["check"]["merged_with"] == self.main(e)
        assert not (e.repo / "b.py").exists()

    def test_nothing_moved_merges_without_a_run(self):
        e = self.env("true")
        (tid,) = self.deliver(e, {"a.py": "a\n"})
        mergecheck.merged_check(e.p, tid)
        merge.accept(e.p, tid)
        runs = self.runs()
        tick.tick(e.p)
        assert (e.task(tid)["status"], self.runs()) == ("done", runs)

    def test_conflict_goes_back_without_a_merged_run(self):
        e = self.env("true")
        a, b = self.deliver(e, {"app.py": "# from A\n", "other.py": "o\n"})
        commit(e.task(b)["worktree"], "app.py", "# from B\n")
        registry.backlog(e.p).set_status(b, "in review")
        e.review(b)
        tick.tick(e.p)
        merge.accept(e.p, a)
        merge.accept(e.p, b)
        runs = self.runs()
        tick.tick(e.p)
        assert e.task(a)["status"] == "done"
        i = e.task(b)
        assert (i["status"], i["conflicts"]) == ("in progress", 1)
        assert self.runs() == runs + 1  # A's merged run only
        assert not [t for t in events(e, b) if t.startswith("checked merged")]

    def test_without_a_test_command_it_merges_as_today(self):
        e = self.env("")
        (tid,) = self.deliver(e, {"a.py": "a\n"})
        merge.accept(e.p, tid)
        tick.tick(e.p)
        i = e.task(tid)
        assert i["status"] == "done"
        assert "merged_with" not in i["check"]

    def test_third_merged_failure_waits_for_the_owner(self):
        e = self.env()
        a, b = self.deliver(e, {"a.py": "a\n", "b.py": "b\n"})
        assert self.runs() == 2  # one per branch, alone: nothing is about to merge yet
        assert "merged_with" not in e.task(a)["check"]
        assert "merged_with" not in e.task(b)["check"]
        merge.accept(e.p, a)
        tick.tick(e.p)
        assert e.task(a)["status"] == "done"
        for n in (1, 2):
            merge.accept(e.p, b)
            tick.tick(e.p)
            i = e.task(b)
            assert (i["status"], i["failures"], i["failure_streak"]) == ("in progress", n, n)
            main = self.main(e)
            if n == 1:
                assert i["check"]["merged_with"] == main  # checked with A already in main
            fix(e, b)
            if n == 1:  # its fix delivers the note, which says what failed
                assert any(main[:9] in c["argv"][-1] and "not on its branch alone" in c["argv"][-1] for c in e.calls())
                assert not (e.repo / "b.py").exists()
            tick.tick(e.p)  # its branch alone passes: the row goes on
            assert e.task(b)["failure_streak"] == n
        merge.accept(e.p, b)
        before = len(e.calls())
        tick.tick(e.p)
        i = e.task(b)
        assert (i["status"], i["failures"], i["check"]["tests"]) == ("in review", 2, "fail")
        assert i.get("accepted") is None
        assert len(e.calls()) == before
        assert not (e.repo / "b.py").exists()

    def older_merged_fail(self, e: Env, tid: str) -> None:
        """IG-13: a merged fail stored before the owner's accept (the stored result may be the machine's)."""
        c = e.task(tid)["check"]
        stored = {**c, "tests": "fail", "merged_with": self.main(e), "at": "2000-01-01 09:32:00"}
        registry.backlog(e.p).update(tid, check=stored, failure_streak=2)
        merge.accept(e.p, tid)

    def test_an_accept_over_an_older_merged_fail_runs_it_again(self):
        e = self.env("true")
        (tid,) = self.deliver(e, {"a.py": "a\n"})
        self.older_merged_fail(e, tid)
        runs = self.runs()
        assert queue.gate_merge(e.p, e.task(tid))
        assert self.runs() == runs + 1
        assert not [t for t in events(e, tid) if t.startswith("its accept lapses")]

    def test_a_fresh_merged_fail_after_such_an_accept_lapses_it_once(self):
        e = self.env("true")
        e.p.cfg["merge"]["test"] = f"basename $PWD >> {self.log}; ! git rev-parse -q --verify MERGE_HEAD >/dev/null"
        (tid,) = self.deliver(e, {"a.py": "a\n"})
        self.older_merged_fail(e, tid)
        runs = self.runs()
        assert not queue.gate_merge(e.p, e.task(tid))
        assert self.runs() == runs + 1
        assert e.task(tid).get("accepted") is None
        assert [t for t in events(e, tid) if t.startswith("its accept lapses")]
        tick.tick(e.p)
        assert self.runs() == runs + 1

    def test_a_git_failure_at_the_merge_is_not_a_test_failure(self):
        e = self.env("true")
        with pytest.raises(DeliveryError):
            check.tests_at(e.p, self.main(e), "x", merge="no-such-commit")

    def test_a_failed_worktree_add_raises(self):
        e = self.env("true")
        with pytest.raises(DeliveryError):
            check.tests_at(e.p, "no-such-commit", "x", merge=self.main(e))
        with pytest.raises(DeliveryError):  # without merge too: git's refusal is no test result
            check.tests_at(e.p, "no-such-commit", "x")

    def redeliver(self, e: Env, tid: str) -> None:
        """The agent takes the note and delivers the same head again (main is already in its branch: nothing to commit)."""
        take_note(e, tid)
        registry.backlog(e.p).set_status(tid, "in review")
        e.review(tid)

    def first_merged_run_fails(self, e: Env) -> None:
        """The first merged run (git's merge in progress in its tree) fails, as on a busy machine; every other run passes."""
        flag = self.log.parent / "failed-once"
        merged = "git rev-parse -q --verify MERGE_HEAD >/dev/null"
        cmd = f"basename $PWD >> {self.log}; if {merged} && [ ! -e {flag} ]; then touch {flag}; exit 1; fi"
        e.p.cfg["merge"]["test"] = cmd

    def test_a_returned_merged_failure_is_checked_again_on_the_same_head(self):
        for autonomy in ("manual", "low"):
            e = self.env("true", autonomy)
            self.first_merged_run_fails(e)
            (tid,) = self.deliver(e, {"a.py": "a\n"})  # low: the autonomy accepts it and its merged run fails
            if autonomy == "manual":
                merge.accept(e.p, tid)
                tick.tick(e.p)
            i = e.task(tid)
            assert (i["status"], i["failures"], i["check"]["tests"]) == ("in progress", 1, "fail"), autonomy
            head, main = i["check"]["head"], self.main(e)
            runs = self.runs()
            self.redeliver(e, tid)
            tick.tick(e.p)  # same head, main unchanged: checked again on the branch, not returned on the stored fail
            if autonomy == "manual":
                assert e.task(tid)["status"] == "in review"
                merge.accept(e.p, tid)
                tick.tick(e.p)
            i = e.task(tid)
            assert (i["status"], i["failures"], self.runs()) == ("done", 1, runs + 2), autonomy  # branch run, merged run
            assert (i["check"]["head"], i["check"]["merged_with"]) == (head, main)

    def test_an_accepted_returned_merged_failure_gets_one_merged_run(self):
        e = self.env("true")
        self.first_merged_run_fails(e)
        (tid,) = self.deliver(e, {"a.py": "a\n"})
        merge.accept(e.p, tid)
        tick.tick(e.p)
        take_note(e, tid)
        registry.backlog(e.p).set_status(tid, "in review")  # the same head, accepted before the queue checks it again
        merge.accept(e.p, tid)
        assert e.task(tid)["check"]["returned"]
        runs = self.runs()
        assert queue.gate_merge(e.p, e.task(tid))
        assert self.runs() == runs + 1

    def test_an_accepted_returned_merged_failure_that_fails_again_goes_back_once(self):
        e = self.env("true")
        e.p.cfg["merge"]["test"] = f"basename $PWD >> {self.log}; ! git rev-parse -q --verify MERGE_HEAD >/dev/null"
        (tid,) = self.deliver(e, {"a.py": "a\n"})
        merge.accept(e.p, tid)
        tick.tick(e.p)
        take_note(e, tid)
        registry.backlog(e.p).set_status(tid, "in review")
        merge.accept(e.p, tid)
        runs = self.runs()
        assert not queue.gate_merge(e.p, e.task(tid))
        i = e.task(tid)
        assert (i["status"], i["failures"], i["check"]["returned"], self.runs()) == ("in progress", 2, True, runs + 1)

    def test_a_stored_merge_closes_without_a_merged_run(self, monkeypatch: pytest.MonkeyPatch):
        """FN-607: the merge landed but was not seen yet; it moved main past the stored check's merged_with. The task
        closes when the merge is seen: no merged run, and never back to its agent."""
        e = self.env("true")
        (tid,) = self.deliver(e, {"a.py": "a\n"})
        mergecheck.merged_check(e.p, tid)
        merge.accept(e.p, tid)
        with monkeypatch.context() as m:
            m.setattr(local.Local, "state", mock.Mock(return_value=ChangeState(False, False)))
            tick.tick(e.p)
        i = e.task(tid)
        assert (i["status"], bool(i["merge"]), self.main(e) != i["check"]["merged_with"]) == ("in review", True, True)
        e.p.cfg["merge"]["test"] = f"basename $PWD >> {self.log}; ! git rev-parse -q --verify MERGE_HEAD >/dev/null"
        runs = self.runs()
        tick.tick(e.p)
        i = e.task(tid)
        assert (i["status"], i.get("failures", 0), self.runs()) == ("done", 0, runs)
        assert not [t for t in events(e, tid) if t.startswith("checked merged")][1:]

    def test_a_second_merged_failure_on_the_same_head_returns_it_as_today(self):
        e = self.env("true")
        e.p.cfg["merge"]["test"] = f"basename $PWD >> {self.log}; test ! -e moved.py"
        (tid,) = self.deliver(e, {"a.py": "a\n"})
        commit(str(e.repo), "moved.py", "m\n")
        merge.accept(e.p, tid)
        tick.tick(e.p)
        for n in (2, 3):
            self.redeliver(e, tid)
            tick.tick(e.p)
            merge.accept(e.p, tid)
            tick.tick(e.p)
            i = e.task(tid)
            if n == 2:  # its second merged fail: back to its agent, as today
                assert (i["status"], i["failures"], i["failure_streak"]) == ("in progress", 2, 2)
        assert (i["status"], i["failures"], i.get("accepted")) == ("in review", 2, None)  # the cap: its accept lapses
        assert any(t.startswith("its accept lapses") for t in events(e, tid))
        runs = self.runs()
        tick.tick(e.p)  # nothing redelivered: nothing runs
        assert self.runs() == runs

    def test_main_tests_and_a_merged_check_do_not_overlap(self, monkeypatch: pytest.MonkeyPatch):
        e = self.env("true")
        (tid,) = self.deliver(e, {"a.py": "a\n"})
        release = self.log.parent / "release"
        e.p.cfg["merge"]["test"] = f"basename $PWD >> {self.log}; while [ main = $(basename $PWD) ] && [ ! -e {release} ]; do sleep 0.05; done"
        commit(str(e.repo), "moved.py", "m\n")  # main moved: its tests are due
        merge.accept(e.p, tid)
        monkeypatch.setattr(util, "BACKGROUND_WAIT_S", 0)
        main_tests.main_tests(e.p)
        runs = self.runs()
        assert not queue.gate_merge(e.p, e.task(tid))  # main's tests hold the turn: the merged check waits
        assert self.runs() == runs
        release.write_text("")
        util.BACKGROUND[check.tests_key(e.p)].join(10)
        assert not queue.gate_merge(e.p, e.task(tid))  # its turn now: started (the tick waits 0 s for it)
        util.BACKGROUND[check.tests_key(e.p)].join(10)
        assert self.runs() == runs + 1
        assert queue.gate_merge(e.p, e.task(tid))

    def test_main_tests_wait_while_a_check_runs(self, monkeypatch: pytest.MonkeyPatch):
        e = self.env("true")
        go = threading.Event()
        busy = threading.Thread(target=go.wait, daemon=True)
        busy.start()
        monkeypatch.setitem(util.BACKGROUND, check.tests_key(e.p), busy)
        main_tests.main_tests(e.p)
        go.set()
        assert not (e.p.state / "ci.json").exists()
        assert "main" not in self.log.read_text().splitlines()
