"""The panel's server against a temporary project: the key is required, the state reads, the owner's actions write
through the same functions as `fm`."""

import json
import os
import tempfile
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import quote

import pytest
from fakerunner import FakeRows
from helpers import BACKLOG_TABLE, Env, install_fm, version_folder

from foreman import launcher, util
from foreman.core.project.config import Project
from foreman.core.project.registry import register
from foreman.core.tasks import backlog
from foreman.providers import ProviderError, registry
from foreman.providers.github.backlog import GitHubBacklog
from foreman.providers.github.types import PermanentError, RateLimited, TransientError
from foreman.providers.runner import State
from foreman.ui.panel import server, views


def start_panel(t: Any) -> None:
    """A demo project with a task in progress, a question and a permission, and the panel serving it, on `t`."""
    t.tmp = tempfile.TemporaryDirectory()
    root = Path(t.tmp.name)
    t.env = {k: os.environ.get(k) for k in ("FOREMAN_REGISTRY",)}
    os.environ["FOREMAN_REGISTRY"] = str(root / "projects.json")
    home = root / "demo"
    home.mkdir()
    # `claude` is /usr/bin/false: no real sessions are listed or stopped
    (home / "foreman.toml").write_text(
        f'[project]\nname = "demo"\nprefix = "DE"\nrepo = "repo"\n\n[agents]\nclaude = "/usr/bin/false"\n{BACKLOG_TABLE}', encoding="utf-8"
    )
    register(home)
    t.p = Project.load(home)
    registry.setup_board(t.p)
    t.triage = registry.backlog(t.p).add("A health finding", status="triage", criteria="it is gone")
    t.work = registry.backlog(t.p).add("Some work", status="ready", criteria="it works")
    registry.backlog(t.p).set_status(t.work, "in progress", agent={"name": "de-2", "short": "abc123"})
    t.qid = registry.backlog(t.p).ask(t.work, "de-2", "Which colour?")
    t.perm = registry.backlog(t.p).ask(t.work, "de-2", "push the tag", kind="permission", action="publish")
    t.srv, t.key = server.make_server(0, token="test-key")
    t.base = f"http://127.0.0.1:{t.srv.server_address[1]}"
    threading.Thread(target=t.srv.serve_forever, daemon=True).start()


def stop_panel(t: Any) -> None:
    t.srv.shutdown()
    t.srv.server_close()
    for k, v in t.env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    t.tmp.cleanup()


class TestPanel:
    tmp: tempfile.TemporaryDirectory[str]
    env: dict[str, str | None]
    p: Project
    triage: str
    work: str
    qid: str
    perm: str
    srv: ThreadingHTTPServer
    key: str
    base: str

    @pytest.fixture(autouse=True)
    def set_up(self) -> Iterator[None]:
        start_panel(self)
        yield
        stop_panel(self)

    def call(self, path: str, body: str | None = None, key: bool = True, headers: dict[str, str] | None = None) -> tuple[int, Any]:
        url = self.base + path + ((("&" if "?" in path else "?") + "key=" + self.key) if key else "")
        req = urllib.request.Request(url, data=body.encode() if body is not None else None, method="POST" if body is not None else "GET", headers=headers or {})
        try:
            with urllib.request.urlopen(req) as r:
                text = r.read().decode()
                return r.status, json.loads(text) if r.headers.get_content_type() == "application/json" else text
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read().decode()

    def test_a_rate_limit_is_answered_as_json(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def spent(q: dict[str, list[str]]) -> views.Obj:
            raise RateLimited("GitHub's rate limit is spent: no call until 12:00:00")

        monkeypatch.setitem(server.VIEWS, "/api/state", spent)
        code, body = self.call("/api/state?p=demo")
        assert (code, json.loads(body)) == (503, {"error": "GitHub's rate limit is spent: no call until 12:00:00"})

    @pytest.mark.parametrize(
        "error", [RateLimited("spent until 12:00"), TransientError("gh: network"), PermanentError("gh: closed"), ProviderError("no repo x/y")]
    )
    def test_a_failed_github_call_on_a_write_is_answered_as_json(self, monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
        def fail(self: GitHubBacklog, *args: object, **keys: object) -> NoReturn:
            raise error

        monkeypatch.setattr(GitHubBacklog, "set_status", fail)
        code, body = self.call(f"/api/go?p=demo&id={self.triage}", "")
        assert (code, json.loads(body)) == (503, {"error": str(error)})

    def test_task_view_carries_the_description(self) -> None:
        report = Path(self.tmp.name) / "r.md"
        report.write_text("Did X")
        done = {"summary": "s", "confused": "", "file": str(report)}
        registry.backlog(self.p).set_status(self.work, "in review", report=done, check={"head": "0123456789abcdef", "at": "then"})
        _, data = self.call(f"/api/task?p=demo&id={self.work}")
        assert "Did X" in data["task"]["description"]
        assert "012345678" in data["task"]["description"]
        _, other = self.call(f"/api/task?p=demo&id={self.triage}")
        assert "description" not in other["task"]

    def test_key_required(self) -> None:
        assert self.call("/api/state", key=False)[0] == 403
        assert self.call("/api/state?key=wrong", key=False)[0] == 403
        assert self.call("/api/go?id=" + self.triage, "", key=False)[0] == 403
        code, _ = self.call("/api/state", key=False, headers={"Cookie": "foreman_key=test-key"})
        assert code == 200
        code, _ = self.call("/api/state", key=False, headers={"Cookie": "fm" + "_key=test-key"})
        assert code == 403

    def test_state(self, request: pytest.FixtureRequest) -> None:
        code, d = self.call("/api/projects")
        assert code == 200
        assert d["projects"][0]["name"] == "demo"
        assert d["projects"][0]["needs"] == 3  # two open questions and the triage task
        code, d = self.call("/api/state?p=demo")
        assert code == 200
        assert {i["id"] for i in d["tasks"]} == {self.triage, self.work}
        assert [q["id"] for q in d["questions"]] == [self.qid, self.perm]
        code, d = self.call(f"/api/task?p=demo&id={self.work}")
        assert code == 200
        assert d["task"]["agent"]["short"] == "abc123"
        assert any("asks the owner" in e["text"] for e in d["events"])
        code, d = self.call("/api/system?p=demo")
        assert code == 200
        assert not d["loop"]["alive"]
        assert "loop-dead" in [f["key"] for f in d["findings"]]
        assert len(d["metrics"]) == 2
        assert d["versions"] == {"loop": None, "panel": launcher.ROOT.name, "installed": None}
        install_fm(request, version_folder(Path(self.tmp.name), "ccc"))  # helpers' HOME: never the machine's own record
        assert self.call("/api/system?p=demo")[1]["versions"]["installed"] == "ccc"
        util.write_json(self.p.state / "loop.json", {"version": "aaa"})
        assert self.call("/api/system?p=demo")[1]["versions"]["loop"] == "aaa"
        assert self.call("/api/state?p=nope")[0] == 404

    def test_answer_and_go(self) -> None:
        code, _ = self.call(f"/api/answer?p=demo&id={quote(self.qid)}", "Blue")
        assert code == 200
        d = registry.backlog(self.p).load()
        q = next(x for x in d["decisions_resolved"] if x["id"] == self.qid)
        assert (q["answer"], q["delivered"]) == ("Blue", False)  # the loop gives it back to de-2
        assert self.call(f"/api/answer?p=demo&id={quote(self.perm)}", "yes")[0] == 409  # a permission: allow/deny
        code, _ = self.call(f"/api/go?p=demo&id={self.triage}", "")
        assert code == 200
        assert backlog.get(registry.backlog(self.p).load(), self.triage)["status"] == "backlog"  # it had criteria: planned first
        assert self.call(f"/api/go?p=demo&id={self.triage}", "")[0] == 409  # no longer in triage

    def test_allow_add_pause(self) -> None:
        assert self.call(f"/api/allow?p=demo&id={quote(self.perm)}", "")[0] == 200
        grants = util.read_json(self.p.state / "grants.json", [])
        assert [(g["task"], g["action"]) for g in grants] == [(self.work, "publish")]
        code, d = self.call("/api/add?p=demo", json.dumps({"title": "New", "criteria": "done"}))
        assert code == 200
        assert backlog.get(registry.backlog(self.p).load(), d["id"])["status"] == "backlog"
        assert self.call("/api/pause?p=demo&on=1", "")[0] == 200
        assert (self.p.state / "paused").exists()
        flying = sum(1 for i in backlog.tasks(registry.backlog(self.p).load()) if i["status"] in ("in progress", "refining", "in review"))
        _, system = self.call("/api/system?p=demo")
        assert isinstance(system, dict)
        assert system["in_flight"] == flying
        evil = {"Origin": "http://127.0.0.1:1"}
        assert self.call("/api/pause?p=demo&on=0", "", headers=evil)[0] == 403
        assert (self.p.state / "paused").exists()


class TestWatchVersion:
    @pytest.fixture(autouse=True)
    def keep_request(self, request: pytest.FixtureRequest) -> None:
        self.request = request  # for the cleanups of helpers

    def serving(self, stale: Callable[[], str], pause: Callable[[float], None] = lambda _s: None) -> threading.Thread:
        srv, _ = server.make_server(0, token="k")
        self.request.addfinalizer(srv.server_close)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.request.addfinalizer(srv.shutdown)
        server.watch_version(srv, 0.05, stale=stale, pause=pause)
        return th

    def test_a_new_version_stops_the_panel(self) -> None:
        th = self.serving(lambda: "foreman@foreman bbb is installed now; this runs aaa")
        th.join(5)  # a guard: it stops at once
        assert not th.is_alive()

    def test_the_same_version_keeps_it_serving(self) -> None:
        """The watcher has looked three times and is held in its pause: the panel still serves. The finalizer lets it go."""
        reached, release = threading.Event(), threading.Event()
        pauses: list[float] = []

        def pause(every_s: float) -> None:
            pauses.append(every_s)
            if len(pauses) >= 3:
                reached.set()
                release.wait(5)  # a guard only: the finalizer sets it

        th = self.serving(lambda: "stopped" if release.is_set() else "", pause)
        self.request.addfinalizer(release.set)
        assert reached.wait(5)
        assert th.is_alive()


def test_a_waiting_agent_reads_waiting() -> None:
    """An agent waiting for an answer (an Orca chat's `blocked`) shows «waiting» on its card's agent line."""
    i = {"id": "TY-1", "agent": {"name": "ty-1", "short": "s", "session": "s"}}
    assert views.with_session(Env().p, i, FakeRows({"s": State.WAITING}))["agent_state"] == "waiting"


def orca_task(kind: str) -> dict[str, Any]:
    return {"id": "TY-1", "title": "Fix the thing", "agent": {"name": "ty-1", "short": "s", "session": "s", "kind": kind}}


def test_an_orca_agent_names_its_chat() -> None:
    """On an orca project the panel names the agent's Orca chat by its title, not `claude attach`."""
    e = Env()
    e.p.cfg["agents"]["runner"] = "orca"
    for kind in ("responsible", "planning"):
        assert views.with_session(e.p, orca_task(kind), FakeRows({"s": State.WORKING}))["agent"]["chat"] == f"TY-1 {kind} · Fix the thing"


def test_a_claude_agent_has_no_chat() -> None:
    """On a claude project the agent carries no chat, so the panel keeps `claude attach SHORT`."""
    assert "chat" not in views.with_session(Env().p, orca_task("responsible"), FakeRows({"s": State.WORKING}))["agent"]
