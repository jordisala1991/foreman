"""Public mode (`[project] public = true`, providers/github/public.py): what the loop sends to GitHub names no task and
carries no factory text, a commit message naming a task or a local path goes back to the agent, and the backlog stays off
the same public repo. On test_github's fake `gh` and bare origin; the project's prefix is TY."""

import json
import re
import subprocess
from pathlib import Path

import pytest
from fakegh import FakeGh
from helpers import Env, fm, git
from test_github import GH

from foreman import proc
from foreman.core.project.config import Project, ProjectError
from foreman.core.review import describe
from foreman.loop import tick
from foreman.providers import registry
from foreman.services.delivery import merge

TITLE, GOAL = "Add retry to uploads", "Retry failed uploads"
PNG = b"\x89PNG\r\n\x1a\n-evidence"


def public(e: Env) -> None:
    toml = e.home / "foreman.toml"
    toml.write_text(toml.read_text().replace('prefix = "TY"', 'prefix = "TY"\npublic = true'))
    e.p = Project.load(e.home)


@pytest.fixture
def g(request: pytest.FixtureRequest) -> GH:
    gh = GH(test="true")
    request.addfinalizer(gh.close)
    public(gh.e)
    return gh


def work(g: GH, msg: str = "Add retry", title: str = TITLE) -> str:
    """A running task with one commit of message `msg`, not pushed."""
    tid = registry.backlog(g.e.p).add(title, status="ready", criteria="y", goal=GOAL)
    tick.tick(g.e.p)
    wt = Path(g.e.task(tid)["worktree"])
    with open(wt / "app.py", "a") as f:
        f.write("# change\n")
    git(wt, "commit", "-qam", msg)
    return tid


def deliver(g: GH, tid: str) -> None:
    """`foreman done` with a report full of factory text and an image, then the review."""
    report = g.e.home / "reports" / f"{tid}.md"
    (report.parent / tid).mkdir(parents=True, exist_ok=True)
    (report.parent / tid / "x.png").write_bytes(PNG)
    report.write_text(f"# {tid}: the report\n\n![the home](x.png)\n\n## Review rounds\nF1 fixed\n")
    registry.backlog(g.e.p).set_status(tid, "in review", report={"summary": "s", "confused": "", "file": str(report)})
    g.e.review(tid)


def origin_has(g: GH, ref: str) -> bool:
    return subprocess.run(["git", "--git-dir", str(g.bare), "rev-parse", "--verify", "-q", ref], capture_output=True).returncode == 0


def events(g: GH, tid: str) -> str:
    return fm(g.e.home, "events", "--json", "--task", tid)


class TestSetting:
    def test_off_by_default_on_with_true_and_refused_otherwise(self):
        e = Env()
        assert e.p.public is False
        public(e)
        assert e.p.public is True
        toml = e.home / "foreman.toml"
        toml.write_text(toml.read_text().replace("public = true", 'public = "yes"'))
        with pytest.raises(ProjectError, match="public"):
            Project.load(e.home)


class TestOutgoing:
    def test_a_task_goes_out_with_no_id_no_report_no_evidence_no_review(self, g: GH):
        tid = work(g)
        tick.tick(g.e.p)  # running: pushed, draft PR
        deliver(g, tid)
        tick.tick(g.e.p)  # checked, described, ready, review
        merge.accept(g.e.p, tid)
        tick.tick(g.e.p)  # merged
        pr = g.state["prs"]["1"]
        assert pr["title"] == TITLE
        assert pr["body"] == describe.wrap(GOAL)
        assert re.fullmatch(r"foreman/add-retry-to-uploads-[a-z]{3}", pr["head"])
        assert pr["head"] == g.e.task(tid)["branch"]
        assert pr["subject"] == TITLE
        assert not pr["draft"]
        assert not origin_has(g, "refs/heads/foreman-evidence")
        assert [c for c in g.calls("api") if any("/reviews" in x for x in c)] == []
        assert g.e.task(tid)["status"] == "done"
        shown = json.loads(fm(g.e.home, "show", tid))
        assert shown["review"]["open"] == 0  # the verdict stays in fm

    def test_cancel_closes_the_pr_without_a_comment(self, g: GH):
        tid = work(g)
        tick.tick(g.e.p)
        fm(g.e.home, "cancel", tid, f"not needed, see {tid}")
        (close,) = g.calls("pr", "close")
        assert "--comment" not in close
        assert g.state["prs"]["1"]["state"] == "CLOSED"


class TestGate:
    def test_an_id_in_a_commit_message_stops_the_push_and_returns_the_task(self, g: GH):
        tid = work(g, "TY-1: add retry")
        tick.tick(g.e.p)  # running: not pushed, not blocked
        branch = "refs/heads/" + g.e.task(tid)["branch"]
        assert not origin_has(g, branch)
        assert g.calls("pr", "create") == []
        assert not g.e.task(tid).get("blocked")
        deliver(g, tid)
        tick.tick(g.e.p)
        i = g.e.task(tid)
        assert i["status"] == "in progress"
        assert not i.get("blocked")
        assert not origin_has(g, branch)
        assert g.calls("pr", "create") == []
        assert "TY-1: add retry" in events(g, tid)
        assert (i.get("failures", 0), i.get("failure_streak", 0)) == (0, 0)  # the cap for failing tests and CI is not spent
        # the agent rewords it and delivers again: it goes out
        git(Path(i["worktree"]), "commit", "--amend", "-qm", "Add retry")
        deliver(g, tid)
        tick.tick(g.e.p)
        assert origin_has(g, branch)
        assert len(g.calls("pr", "create")) == 1

    def test_a_legitimate_public_message_goes_out(self, g: GH):
        tid = work(g, "Release v0.2.0, see https://example.com/notes")
        tick.tick(g.e.p)
        assert origin_has(g, "refs/heads/" + g.e.task(tid)["branch"])
        assert len(g.calls("pr", "create")) == 1

    def test_a_local_path_in_a_commit_message_is_not_pushed(self, g: GH):
        tid = work(g, f"Add retry\n\nlogs in {Path.home()}/x.log")
        tick.tick(g.e.p)
        assert not origin_has(g, "refs/heads/" + g.e.task(tid)["branch"])
        assert not g.e.task(tid).get("blocked")

    def test_an_id_in_the_title_blocks_for_the_owner(self, g: GH):
        tid = work(g, title="Fix TY-3 regression")
        tick.tick(g.e.p)
        blocked = g.e.task(tid)["blocked"]
        assert "TY-3" in blocked and "title" in blocked
        assert not origin_has(g, "refs/heads/" + g.e.task(tid)["branch"])
        assert g.calls("pr", "create") == []
        assert "cancel the task and file it again" in blocked  # what clears it: a running task's title cannot be edited
        with pytest.raises(SystemExit, match="already has the old text"):
            fm(g.e.home, "edit", tid, "--title", "Fix the upload regression")


class TestBacklogSetup:
    @pytest.fixture
    def fake(self, monkeypatch: pytest.MonkeyPatch) -> FakeGh:
        f = FakeGh()
        monkeypatch.setattr(proc, "run", f)
        return f

    def env(self, repo: str, on: bool) -> Env:
        e = Env()
        git(e.repo, "remote", "add", "origin", "https://github.com/o/r.git")
        with (e.home / "foreman.toml").open("a") as f:
            f.write(f'[backlog]\nkind = "github"\nrepo = "{repo}"\nproject = 1\n')
        e.p = Project.load(e.home)
        if on:
            public(e)
        return e

    def test_setup_refuses_the_same_public_repo(self, fake: FakeGh):
        with pytest.raises(SystemExit, match=r"public = true: the backlog in o/r's issues would be public"):
            fm(self.env("o/r", True).home, "backlog", "setup")
        assert fake.calls == []

    def test_setup_goes_on_with_another_repo_or_public_off(self, fake: FakeGh):
        assert "Status: options replaced" in fm(self.env("o/private", True).home, "backlog", "setup")
        assert "already set up" in fm(self.env("O/R", False).home, "backlog", "setup")  # the same fake Board, set up above

    def test_cutover_refuses_the_same_public_repo(self, fake: FakeGh):
        e = Env()
        git(e.repo, "remote", "add", "origin", "git@github.com:o/r.git")
        public(e)
        e.p.set_paused(True)
        with pytest.raises(SystemExit, match="would be public"):
            fm(e.home, "backlog", "cutover", "--repo", "O/r", "--project", "1")
        assert fake.calls == []
