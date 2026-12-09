"""The local files of a project whose backlog is on GitHub (DESIGN.md «Every key of a task», «The statuses»), in
`<home>/state/`: `runs.json` (each task's local keys), `questions.json` (the owner's questions and the agents' messages),
`closed.json` (the tasks fm closed, as read back), `backlog-snapshot.json` (each open task's status after the last pass or
write) and `backlog-cards.json` (the Board's side of each open task after the last pass or write: what the panel and watch
show). Read and written under the backlog lock by `GitHubBacklog`. The one module that names `<home>/backlog.json`: the
file a cutover to GitHub left, only read."""

from pathlib import Path
from typing import Any, NamedTuple

from ... import util
from ...core.tasks.backlog import CLOSED, BacklogError, Task


class Cards(NamedTuple):
    """The Board's side of the open tasks, as the pass read them, and the closed blockers: what the panel and watch show."""

    tasks: list[Task]
    stubs: list[Task]


class Files:
    def __init__(self, state: Path, home: Path) -> None:
        self.state = state
        self.home = home

    def _object(self, name: str, default: object) -> dict[str, Any] | None:
        f = self.state / name
        raw: object = util.read_json(f, default)
        if raw is None:
            return None
        o = util.json_object(raw)
        if o is None:
            raise BacklogError(f"{f}: expected an object, found {raw!r}"[:300])
        return o

    def runs(self) -> dict[str, Task]:
        """Task id → its local keys."""
        return self._object("runs.json", {}) or {}

    def save_runs(self, runs: dict[str, Task]) -> None:
        util.write_json(self.state / "runs.json", runs)

    def questions(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """(the open questions, the resolved ones and the messages for agents)."""
        o = self._object("questions.json", {}) or {}
        return list(o.get("decisions", [])), list(o.get("decisions_resolved", []))

    def save_questions(self, open_: list[dict[str, Any]], resolved: list[dict[str, Any]]) -> None:
        util.write_json(self.state / "questions.json", {"decisions": open_, "decisions_resolved": resolved})

    def closed(self) -> list[Task]:
        """The tasks fm closed on GitHub, as it kept them: a list of tasks, each with its id and status."""
        f = self.state / "closed.json"
        return _tasks(f, util.read_json(f, []), "a list of closed tasks, each with its id and status", CLOSED)

    def frozen(self) -> list[Task]:
        """The tasks of the frozen `<home>/backlog.json` (any status); none when there is no file or it has no tasks."""
        f = self.home / "backlog.json"
        o = util.json_object(util.read_json(f, {}))
        if o is None:
            raise BacklogError(f"{f}: expected an object with tasks")
        return _tasks(f, o.get("tasks", []), "tasks, each with its id and status")

    def keep(self, task: Task) -> None:
        """Keeps a task fm closed, in place of one with its id."""
        util.write_json(self.state / "closed.json", [*(t for t in self.closed() if t["id"] != task["id"]), task])

    def snapshot(self) -> dict[str, str] | None:
        """Open task id → its status; None before the first pass."""
        o = self._object("backlog-snapshot.json", None)
        if o is None:
            return None
        return {k: str(v) for k, v in (util.json_object(o.get("statuses")) or {}).items()}

    def save_snapshot(self, statuses: dict[str, str]) -> None:
        util.write_json(self.state / "backlog-snapshot.json", {"statuses": statuses})

    def cards(self) -> Cards | None:
        """The Board's side of the open tasks after the last pass or write; None before the first pass."""
        f = self.state / "backlog-cards.json"
        o = self._object("backlog-cards.json", None)
        if o is None:
            return None
        lists = [util.json_list(o.get(k)) for k in ("tasks", "stubs")]
        rows = [[x for t in r if (x := util.json_object(t)) is not None] for r in lists]
        if any(len(a) != len(b) for a, b in zip(rows, lists, strict=True)) or "tasks" not in o or "stubs" not in o:
            raise BacklogError(f"{f}: expected the tasks and the stubs, each a list of tasks")
        return Cards(rows[0], rows[1])

    def save_cards(self, cards: Cards) -> None:
        util.write_json(self.state / "backlog-cards.json", {"tasks": cards.tasks, "stubs": cards.stubs})


def _tasks(f: Path, raw: object, expected: str, statuses: tuple[str, ...] | None = None) -> list[Task]:
    """The rows of `raw`, a list of tasks each with its id and status (one of `statuses`, when given); else BacklogError."""
    rows = util.json_list(raw)
    tasks = [o for t in rows if (o := util.json_object(t)) is not None]
    if rows is not raw or len(tasks) != len(rows) or not all(isinstance(t.get("id"), str) and _status(t, statuses) for t in tasks):
        raise BacklogError(f"{f}: expected {expected}")
    return tasks


def _status(t: Task, statuses: tuple[str, ...] | None) -> bool:
    return isinstance(t.get("status"), str) if statuses is None else t.get("status") in statuses
