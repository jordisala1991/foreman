"""A GitHub project for the provider's tests: a fake `gh` on PATH (it keeps its PRs in gh.json and logs each call) and a
bare repo as origin. The provider is forced with `provider = "github"` because the origin is a local path."""

import json
import os
import subprocess
import textwrap
from typing import Any

import fakegh
from helpers import Env, git

from foreman import providers
from foreman.loop import tick
from foreman.providers import registry
from foreman.providers.github import provider

FAKE_GH = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json, os, re, sys
    d = os.path.dirname(os.path.abspath(__file__))
    a = sys.argv[1:]
    f = os.path.join(d, "gh.json")
    s = json.load(open(f)) if os.path.exists(f) else {"prs": {}, "ci": "pass", "lag": False}
    open(os.path.join(d, "gh.log"), "a").write(json.dumps(a) + "\\n")
    def flag(n):
        return a[a.index(n) + 1] if n in a else None
    def save():
        json.dump(s, open(f, "w"))
    if s.get("fail_always") == a[:2]:
        print("HTTP 502", file=sys.stderr)
        sys.exit(1)
    if s.get("fail_once") == a[:2]:
        s["fail_once"] = None
        save()
        print("HTTP 502", file=sys.stderr)
        sys.exit(1)
    if a[:2] == ["pr", "create"] and flag("--head") == s.get("reject"):
        s["reject"] = None  # GitHub says this once, right after a push, then it works
        save()
        print("GraphQL: Head sha can't be blank, Base sha can't be blank", file=sys.stderr)
        sys.exit(1)
    if a[:2] == ["pr", "create"] and flag("--head") == s.get("flaky"):
        print("HTTP 502", file=sys.stderr)
        sys.exit(1)
    if a[:2] == ["repo", "view"]:
        print("o/r" if "nameWithOwner" in a else "https://github.com/o/r")
        sys.exit(0)
    if a[:2] == ["api", "graphql"]:
        import subprocess
        def node(n, pr):
            sha = subprocess.run(["git", "ls-remote", "origin", "refs/heads/" + pr["head"]], capture_output=True, text=True).stdout.split()[:1]
            runs = [{"__typename": "CheckRun", "name": c, "conclusion": "FAILURE", "detailsUrl": u} for c, u in s.get("failed", [])]
            runs.append({"__typename": "CheckRun", "name": "build", "conclusion": "SUCCESS", "detailsUrl": "https://ci/build"})
            roll = None if s["ci"] == "none" else {"state": {"pass": "SUCCESS", "fail": "FAILURE", "pending": "PENDING"}[s["ci"]], "contexts": {"nodes": runs}}
            return {"number": int(n), "headRefOid": sha[0] if sha else "", "commits": {"nodes": [{"commit": {"statusCheckRollup": roll}}]}}
        one = [x for x in a if x.startswith("number=")]
        if one:  # a PR on its own, open or not
            print(json.dumps({"data": {"repository": {"pullRequest": node(one[0][7:], s["prs"][one[0][7:]])}}}))
        else:
            nodes = [node(n, pr) for n, pr in s["prs"].items() if pr["state"] == "OPEN" and n not in s.get("hidden", [])]
            print(json.dumps({"data": {"repository": {"pullRequests": {"nodes": nodes}}}}))
        sys.exit(0)
    if a[:1] == ["api"]:
        url = next(x for x in a if x.startswith("repos/"))
        parts = url.split("/")
        tail = parts[5:]
        if parts[4].isdigit() and tail[:1] == ["reviews"] and len(tail) == 3:
            bodies = s["prs"][parts[4]].get("review_comments", [])
            for n, b in enumerate(bodies, 1):
                print(n, *re.findall(r"<!-- foreman:[a-z0-9-]+ -->", b))
            sys.exit(0)
        if parts[4].isdigit() and tail[:1] == ["reviews"] and len(tail) == 2:
            if s.get("fail_put"):
                print("HTTP 404", file=sys.stderr)
                sys.exit(1)
            pr = s["prs"][parts[4]]
            pr["reviews"][int(tail[1]) - 1]["body"] = json.load(sys.stdin)["body"]
            save()
            print("{}")
            sys.exit(0)
        if parts[4].isdigit() and tail in (["reviews"], ["comments"]):
            pr = s["prs"][parts[4]]
            if "-X" in a:
                body = json.load(sys.stdin)
                if s.get("reject_inline") and body["comments"]:
                    print("HTTP 422", file=sys.stderr)
                    sys.exit(1)
                pr.setdefault("reviews", []).append(body)
                for c in body["comments"]:
                    pr.setdefault("review_comments", []).append(c["body"])
                save()
                print(json.dumps({"id": len(pr["reviews"])}))
            else:
                bodies = [r["body"] or "" for r in pr.get("reviews", [])] if tail == ["reviews"] else pr.get("review_comments", [])
                for b in bodies:
                    for m in re.findall(r"<!-- foreman:[a-z0-9-]+ -->", b):
                        print(m)
            sys.exit(0)
        print(s.get("api_sha") or "null")
        sys.exit(0)
    if a[:2] == ["pr", "create"]:
        n = str(len(s["prs"]) + 1)
        s["prs"][n] = {"draft": "--draft" in a, "state": "OPEN", "comments": [], "head": flag("--head"), "title": flag("--title"), "body": flag("--body")}
        save()
        print("https://github.com/o/r/pull/" + n)
        sys.exit(0)
    if s.get("refuse_merge") and a[:2] == ["pr", "merge"]:
        print(s["refuse_merge"], file=sys.stderr)
        sys.exit(1)
    pr = s["prs"][a[2]]
    if a[:2] == ["pr", "merge"] and pr["draft"]:
        print("Pull Request is still a draft", file=sys.stderr)
        sys.exit(1)
    if a[:2] == ["pr", "ready"]:
        pr["draft"] = False
    elif a[:2] == ["pr", "edit"]:
        pr["title"] = flag("--title")
        pr["body"] = flag("--body")
        pr["edits"] = pr.get("edits", 0) + 1
    elif a[:2] == ["pr", "view"] and "body" in a:
        print(json.dumps({"body": pr["body"]}))
    elif a[:2] == ["pr", "diff"]:
        print(s.get("diff", ""))
    elif a[:2] == ["pr", "comment"]:
        pr["comments"].append(flag("--body"))
    elif a[:2] == ["pr", "close"]:
        pr["state"] = "CLOSED"
        pr["comments"].append(flag("--comment"))
    elif a[:2] == ["pr", "merge"]:
        pr["strategy"] = a[3].lstrip("-")
        pr["subject"] = flag("--subject")
        if not s["lag"]:
            pr["state"] = "MERGED"
    elif a[:2] == ["pr", "view"] and s.get("bad_view"):
        print(json.dumps({"state": "SIDEWAYS", "number": "one"}))
    elif a[:2] == ["pr", "view"]:
        mc = {"oid": "c0ffee"} if pr["state"] == "MERGED" and not s.get("no_oid") else None
        print(json.dumps({"number": int(a[2]), "url": "https://github.com/o/r/pull/" + a[2], "isDraft": pr["draft"], "state": pr["state"], "mergeCommit": mc}))
    save()
""")


class GH:
    """A GitHub project: origin is a bare repo, `gh` is the fake."""

    def __init__(self, extra: str = "", **kw: Any) -> None:
        self.e = Env(**kw)
        e = self.e
        self.bare = e.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", str(self.bare)], check=True)
        git(e.repo, "remote", "add", "origin", str(self.bare))
        git(e.repo, "push", "-q", "origin", "main")
        (e.bin / "gh").write_text(FAKE_GH)
        (e.bin / "gh").chmod(0o755)
        e.gh.rest = fakegh.REAL_RUN  # the provider's gh calls go to the script above
        self.path = os.environ["PATH"]
        os.environ["PATH"] = f"{e.bin}:{self.path}"
        toml = e.home / "foreman.toml"
        toml.write_text(toml.read_text().replace("[merge]", f'[merge]\nprovider = "github"\n{extra}'))
        e.p = type(e.p).load(e.home)
        self.poll, provider.POLL = provider.POLL, 0  # a pending answer is read again at every call, unless a test says otherwise

    def close(self) -> None:
        os.environ["PATH"] = self.path
        provider.POLL = self.poll

    @property
    def state(self) -> dict[str, Any]:
        return json.loads((self.e.bin / "gh.json").read_text()) if (self.e.bin / "gh.json").exists() else {"prs": {}}

    def set(self, **kw: object) -> None:
        s: dict[str, Any] = {"prs": {}, "ci": "pass", "lag": False, **self.state, **kw}
        (self.e.bin / "gh.json").write_text(json.dumps(s))

    def calls(self, *prefix: str) -> list[list[str]]:
        f = self.e.bin / "gh.log"
        rows = [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []
        return [r for r in rows if r[: len(prefix)] == list(prefix)]

    def seed(self, n: int = 1, branch: str = "foreman/ty-1", **pr: Any) -> providers.Change:  # the branch pushed and PR `n` open: no task, no tick
        git(self.e.repo, "push", "-q", "origin", f"main:refs/heads/{branch}")
        fields: dict[str, Any] = {"draft": False, "state": "OPEN", "comments": [], "head": branch, "title": "x", "body": "", **pr}
        self.set(prs={**self.state["prs"], str(n): fields})
        return providers.Change(id=f"TY-{n}", title="x", branch=branch, head=git(self.e.repo, "rev-parse", "main").strip(), pr=n)

    def work(self, push: bool = True) -> str:
        """A running task with one commit, pushed or not."""
        e = self.e
        tid = registry.backlog(e.p).add("x", status="ready", criteria="y")
        tick.tick(e.p)
        wt = e.repo.parent / e.task(tid)["worktree"]
        with open(wt / "app.py", "a") as f:
            f.write("# change\n")
        git(wt, "commit", "-qam", "change")
        if push:
            git(wt, "push", "-q", "origin", e.task(tid)["branch"])
        return tid

    def deliver(self, tid: str) -> None:
        registry.backlog(self.e.p).set_status(tid, "in review", report={"summary": "s", "confused": ""})
        self.e.review(tid)
