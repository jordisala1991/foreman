"""A stand-in for `proc.run` that answers `gh` as GitHub does for the backlog on GitHub (providers/github/api, board, issues,
writes): a Board (fields, Status options, workflows), the repo's labels, its issues and pull requests, each write changing
them, counters of requests, reads and mutations, field writes it drops, reads that lag a field write, the closes it saw, and a switchable rate limit.
Other programs pass through to the real `proc.run`; a `gh` call it does not model goes to `rest` when a test sets it, else fails
the test. The autouse fixture `fake_gh` (conftest.py) installs one per test."""

import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from foreman import proc
from foreman.core.tasks import board

REAL_RUN = proc.run
FIELD_KIND = {f.name: f.kind for f in board.FIELDS}


@dataclass
class Spec:
    """An issue of the fake repo, as the test sets it."""

    number: int
    title: str = "t"
    body: str = ""
    state: str = "OPEN"
    reason: str | None = None
    created: str = "2026-11-20T08:00:00Z"
    closed: str | None = None
    parent: int | None = None
    blockers: list[int] = field(default_factory=list[int])
    fields: dict[str, str | int] = field(default_factory=dict[str, str | int])
    carded: bool = True
    labels: list[str] = field(default_factory=list[str])


def stored(s: str) -> str:
    """Text as GitHub keeps it: ESC becomes the two characters ^[."""
    return s.replace("\x1b", "^[")


class FakeGh:
    def __init__(self) -> None:
        self.fields: dict[str, dict[str, Any]] = {
            "Title": {"id": "F-title", "name": "Title", "dataType": "TITLE"},
            "Status": {"id": "F-status", "name": "Status", "dataType": "SINGLE_SELECT", "options": self._opts(("Todo", "In Progress", "Done"))},
        }
        self.workflows = [{"id": f"W{n}", "name": name} for n, name in enumerate(("Item closed", "Pull request merged", "Auto-close issue"))]
        self.labels: set[str] = set()
        self.issues: dict[int, Spec] = {}
        self.prs: set[int] = set()
        self.field_total: int | None = None  # fields.totalCount, when it is not the number of fields
        self.workflow_total: int | None = None
        self.limited = False
        self.reset = int(time.time()) + 3600
        self.reads = 0  # Open, More and Issue requests
        self.mutations = 0
        self.graphql = 0  # every GraphQL request
        self.drop: set[str] = set()  # field names whose writes are silently ignored
        self.lag = 0  # the next `lag` Issue reads after a field write answer with the fields as they were before that write
        self._stale: tuple[int, dict[str, str | int], int] | None = None  # (issue, its fields before the write, reads left)
        self.closes: list[tuple[int, str, str]] = []  # (number, reason, the Status written in the same request)
        self.hook: Callable[[str], None] = lambda op: None  # called with each request's name before it runs
        self.calls: list[list[str]] = []  # every gh argv
        self.query = ""  # the request being answered
        self.rest: Callable[..., proc.Result] | None = None  # the answer to a gh call this fake does not model; None: the test fails
        self.resources: dict[str, tuple[int, int]] = {"core": (5000, self.reset + 1800), "graphql": (0, self.reset)}  # rate_limit: (remaining, reset)
        self.rate_limit_calls = 0

    def settle(self) -> None:
        """Zero the counters: a test counts what it does, not its setup."""
        self.calls, self.closes = [], []
        self.reads = self.mutations = self.graphql = self.rate_limit_calls = 0

    @staticmethod
    def _opts(names: Sequence[str]) -> list[dict[str, str]]:
        return [{"id": f"O-{n}", "name": n} for n in names]

    def dump(self) -> dict[str, Any]:
        """The state a live proof reads, as JSON-safe data: the Board, the labels, the issues and the pull requests."""
        return {
            "fields": self.fields,
            "workflows": self.workflows,
            "labels": sorted(self.labels),
            "issues": {str(n): asdict(s) for n, s in self.issues.items()},
            "prs": sorted(self.prs),
        }

    def load(self, d: dict[str, Any]) -> None:
        """Set the state `dump` returned."""
        self.fields = d["fields"]
        self.workflows = d["workflows"]
        self.labels = set(d["labels"])
        self.issues = {int(n): Spec(**s) for n, s in d["issues"].items()}
        self.prs = set(d["prs"])

    def add(self, number: int, **kw: Any) -> Spec:
        s = Spec(number, **kw)
        self.issues[number] = s
        return s

    def __call__(
        self, args: Sequence[str], *, cwd: Path | None = None, timeout: float = 60, env: Mapping[str, str] | None = None, input: str | None = None
    ) -> proc.Result:
        if args[:1] != ["gh"]:
            return REAL_RUN(args, cwd=cwd, timeout=timeout, env=env, input=input)
        a = list(args[1:])
        if not self.models(a, input):
            assert self.rest is not None, a
            return self.rest(args, cwd=cwd, timeout=timeout, env=env, input=input)
        self.calls.append(a)
        if a[:2] == ["api", "graphql"]:
            self.graphql += 1
        if a[:2] == ["api", "rate_limit"]:
            self.rate_limit_calls += 1
            resources = {k: {"remaining": n, "reset": at} for k, (n, at) in self.resources.items()}
            return proc.Result(0, json.dumps({"resources": resources}), "")
        if self.limited:
            body = {"errors": [{"type": "RATE_LIMITED", "message": "API rate limit already exceeded for user ID 1."}]}
            return proc.Result(1, json.dumps(body), "gh: API rate limit already exceeded for user ID 1.\n")
        if a[:2] == ["label", "create"]:
            self.labels.add(a[2])
            return proc.Result(0, "", "")
        req = json.loads(input or "{}")
        m = re.match(r"\s*(?:query|mutation) (\w+)", req["query"])
        assert m, req["query"]
        self.hook(m[1])
        self.query = req["query"]
        out: dict[str, Any] = getattr(self, f"_{m[1]}")(req["variables"])
        return proc.Result(1 if "errors" in out else 0, json.dumps(out), "gh: errors\n" if "errors" in out else "")

    def models(self, a: list[str], input: str | None) -> bool:
        """`gh a` is a call this fake answers: rate_limit, label create, or a GraphQL request it has an operation for."""
        if a[:2] in (["api", "rate_limit"], ["label", "create"]):
            return True
        if a != ["api", "graphql", "--input", "-"]:
            return False
        m = re.match(r"\s*(?:query|mutation) (\w+)", json.loads(input or "{}").get("query", ""))
        return m is not None and hasattr(self, f"_{m[1]}")

    # --- the operations, by name ---

    def _Setup(self, v: dict[str, Any]) -> dict[str, Any]:
        repo = {"id": "R", "label": {"id": "L"} if v["label"] in self.labels else None}
        fields = {"totalCount": self.field_total or len(self.fields), "nodes": list(self.fields.values())}
        workflows = {"totalCount": self.workflow_total or len(self.workflows), "nodes": list(self.workflows)}
        project = {"id": "P", "fields": fields, "workflows": workflows}
        return {"data": {"repository": repo, "repositoryOwner": {"projectV2": project}, "rateLimit": {"cost": 1}}}

    def _UpdateStatus(self, v: dict[str, Any]) -> dict[str, Any]:
        self.mutations += 1
        status = next(f for f in self.fields.values() if f["id"] == v["field"])
        status["options"] = self._opts([o["name"] for o in v["options"]])
        return {"data": {"updateProjectV2Field": {"projectV2Field": {"id": v["field"]}}}}

    def _CreateField(self, v: dict[str, Any]) -> dict[str, Any]:
        self.mutations += 1
        f: dict[str, Any] = {"id": f"F-{v['name']}", "name": v["name"], "dataType": v["type"]}
        if v["options"] is not None:
            f["options"] = self._opts([o["name"] for o in v["options"]])
        self.fields[v["name"]] = f
        return {"data": {"createProjectV2Field": {"projectV2Field": {"id": f["id"]}}}}

    def _DeleteWorkflow(self, v: dict[str, Any]) -> dict[str, Any]:
        self.mutations += 1
        self.workflows = [w for w in self.workflows if w["id"] != v["id"]]
        return {"data": {"deleteProjectV2Workflow": {"deletedWorkflowId": v["id"]}}}

    def _Open(self, v: dict[str, Any]) -> dict[str, Any]:
        self.reads += 1
        found = [s for s in self.issues.values() if s.state == "OPEN"]
        issues = self.page(found, self._first("issues"), v.get("after"), self.node)
        repo = {"id": "R", "label": {"id": "L"} if board.LABEL in self.labels else None, "issues": issues}
        project = {"id": "P", "fields": {"nodes": list(self.fields.values())}}
        return {"data": {"repository": repo, "repositoryOwner": {"projectV2": project}, "rateLimit": {"cost": 2}}}

    def _More(self, v: dict[str, Any]) -> dict[str, Any]:
        """The next page of one nested list of an issue (`node(id:)`), for the list the request names."""
        self.reads += 1
        s = self._spec(v["id"])
        key = re.search(r"\.\.\. on Issue\{\s*(\w+)\(first:(\d+)", self.query)
        assert key
        page = (
            self.page(s.labels, int(key[2]), v.get("after"), lambda n: {"name": n})
            if key[1] == "labels"
            else self.page(s.blockers, int(key[2]), v.get("after"), self.linked)
        )
        return {"data": {"issue": {key[1]: page}}}

    def _first(self, key: str) -> int:
        """The `first:N` the request being answered asks of the list `key`."""
        m = re.search(rf"{key}\(([^)]*,)?first:(\d+)", self.query)
        assert m, self.query
        return int(m[2])

    @staticmethod
    def page[T](items: Sequence[T], first: int, after: str | None, make: Callable[[T], dict[str, Any]]) -> dict[str, Any]:
        """A GraphQL connection: `first` items from the cursor `after` (the index of the next item), with its pageInfo."""
        start = int(after or 0)
        end = start + first
        return {"pageInfo": {"hasNextPage": end < len(items), "endCursor": str(end)}, "nodes": [make(x) for x in items[start:end]]}

    def _Issue(self, v: dict[str, Any]) -> dict[str, Any]:
        self.reads += 1
        n = v["number"]
        if n in self.prs:
            return {"data": {"repository": {"issueOrPullRequest": {"__typename": "PullRequest"}}}}
        if n not in self.issues:
            return {"data": {"repository": {"issueOrPullRequest": None}}, "errors": [{"type": "NOT_FOUND", "message": f"no issue {n}"}]}
        s = self.issues[n]
        if self._stale and self._stale[0] == n and self._stale[2] > 0:
            s = replace(s, fields=self._stale[1])
            self._stale = (n, self._stale[1], self._stale[2] - 1)
        return {"data": {"repository": {"issueOrPullRequest": {"__typename": "Issue", **self.node(s)}}}}

    # --- an issue as GitHub answers it ---

    def linked(self, n: int) -> dict[str, Any]:
        s = self.issues[n]
        return {"number": n, "title": s.title, "state": s.state, "stateReason": s.reason, "createdAt": s.created, "closedAt": s.closed}

    def node(self, s: Spec) -> dict[str, Any]:
        card: dict[str, Any] = {"id": f"IT{s.number}", "project": {"number": 1, "owner": {"login": "o"}}}
        for i, f in enumerate(board.FIELDS):
            val = s.fields.get(f.name)
            kind = FIELD_KIND[f.name]
            card[f"f{i}"] = None if val is None else {"name": val} if kind == "SINGLE_SELECT" else {"text": val} if kind == "TEXT" else {"number": float(val)}
        other = {"id": "IT-other", "project": {"number": 7, "owner": {"login": "o"}}, **{f"f{i}": None for i in range(len(board.FIELDS))}}
        return {
            "number": s.number,
            "title": s.title,
            "body": s.body,
            "state": s.state,
            "stateReason": s.reason,
            "createdAt": s.created,
            "closedAt": s.closed,
            "id": f"I{s.number}",
            "labels": self.page(s.labels, self._first("labels"), None, lambda n: {"name": n}),
            "parent": None if s.parent is None else {"number": s.parent},
            "blockedBy": self.page(s.blockers, self._first("blockedBy"), None, self.linked),
            "projectItems": {"nodes": [other, card] if s.carded else [other]},
        }

    # --- the writes (providers/github/writes.py), each changing a Spec ---

    def _spec(self, node: str) -> Spec:
        return self.issues[int(node.removeprefix("IT").removeprefix("I"))]

    def _File(self, v: dict[str, Any]) -> dict[str, Any]:
        self.mutations += 1
        n = max([*self.issues, *self.prs], default=0) + 1
        self.add(n, title=stored(v["title"]), body=stored(v["body"]), carded=False, created=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        return {"data": {"createIssue": {"issue": {"id": f"I{n}", "number": n}}}}

    def _Card(self, v: dict[str, Any]) -> dict[str, Any]:
        self.mutations += 1
        self._spec(v["issue"]).carded = True
        self._link(v)
        return {"data": {"addProjectV2ItemById": {"item": {"id": v["issue"].replace("I", "IT", 1)}}}}

    def _Body(self, v: dict[str, Any]) -> dict[str, Any]:
        self.mutations += 1
        s = self._spec(v["id"])
        s.title, s.body = stored(v["title"]), stored(v["body"])
        return {"data": {"updateIssue": {"clientMutationId": None}}}

    def _Fields(self, v: dict[str, Any]) -> dict[str, Any]:
        self.mutations += 1
        s = self._spec(v["item"])
        self._stale = (s.number, dict(s.fields), self.lag)
        by_id = {f["id"]: f for f in self.fields.values()}
        for _, fid, key, val in re.findall(
            r"(\w+):updateProjectV2ItemFieldValue\(input:\{projectId:\$project,itemId:\$item,fieldId:\$(\w+),value:\{(\w+):\$(\w+)\}", self.query
        ):
            f, value = by_id[v[fid]], v[val]
            if f["name"] not in self.drop:
                if key == "singleSelectOptionId":
                    s.fields[f["name"]] = next(o["name"] for o in f["options"] if o["id"] == value)
                else:
                    s.fields[f["name"]] = int(value) if key == "number" else stored(value)
        for _, fid in re.findall(r"(\w+):clearProjectV2ItemFieldValue\(input:\{projectId:\$project,itemId:\$item,fieldId:\$(\w+)\}", self.query):
            if (name := by_id[v[fid]]["name"]) not in self.drop:
                s.fields.pop(name, None)
        if "closeIssue" in self.query:
            s.state, s.reason, s.closed = "CLOSED", v["reason"], time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            self.closes.append((s.number, v["reason"], str(s.fields.get("Status", ""))))
        return {"data": {}}

    def _Links(self, v: dict[str, Any]) -> dict[str, Any]:
        self.mutations += 1
        self._link(v)
        return {"data": {}}

    def _link(self, v: dict[str, Any]) -> None:
        """The parent and blocker mutations of the request (Links, or a Card's)."""
        s = self._spec(v["issue"])
        if "addSubIssue" in self.query:
            s.parent = self._spec(v["parent"]).number
        for op, name in re.findall(r"\w+:(addBlockedBy|removeBlockedBy)\(input:\{issueId:\$issue,blockingIssueId:\$(\w+)\}", self.query):
            n = self._spec(v[name]).number
            s.blockers = [*s.blockers, n] if op == "addBlockedBy" else [b for b in s.blockers if b != n]

    def _Label(self, v: dict[str, Any]) -> dict[str, Any]:
        self.mutations += 1
        s = self._spec(v["id"])
        s.labels = [*s.labels, board.LABEL]
        return {"data": {}}

    def _Unlabel(self, v: dict[str, Any]) -> dict[str, Any]:
        self.mutations += 1
        s = self._spec(v["id"])
        s.labels = [x for x in s.labels if x != board.LABEL]
        return {"data": {}}

    def _Nodes(self, v: dict[str, Any]) -> dict[str, Any]:
        self.reads += 1
        found = {f"n{n}": {"id": f"I{n}"} if int(n) in self.issues else None for n in re.findall(r"n(\d+):issue", self.query)}
        return {"data": {"repository": found}}
