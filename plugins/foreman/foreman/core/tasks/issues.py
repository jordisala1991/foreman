"""An issue of the Board's repo as fm's task (DESIGN.md «Every key of a task»). Pure: the adapter reads GitHub's answer into
`Issue`, typed at its border, and these functions make the task dict the port hands out."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import cast

from ... import util
from . import board
from .backlog import CLOSED, STATUSES, Acceptance, BacklogError, Task
from .ids import task_id

CLOSED_AS = {"COMPLETED": "done", "NOT_PLANNED": "canceled", "DUPLICATE": "duplicate"}  # other closed reasons: closed undone
TEXTS = (("model", "Model"), ("effort", "Effort"), ("type", "Task type"), ("repo", "Repo key"), ("source", "Source"))  # key, Board field
# The task keys that live on GitHub; every other key is local (`<home>/state/runs.json`). Of `acceptance`, goal and criteria.
MAPPED = (
    ("id", "title", "status", "blocked", "detail", "priority", "created", "closed", "acceptance")
    + tuple(k for k, _ in TEXTS)
    + (
        "parent",
        "blocked_by",
        "chain",
    )
)
SHOWN = ("goal", "criteria")
CONTROL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f]")  # a CSI sequence, else a C0 control but tab and newline
LEGACY_MARK = re.compile(r"<!-- foreman:legacy-id=[^>]*-->")


@dataclass(frozen=True)
class Linked:
    """An issue another one points at (a blocker), with what the read brings of it."""

    number: int
    title: str
    state: str  # OPEN | CLOSED
    reason: str  # COMPLETED | NOT_PLANNED | DUPLICATE | ""
    created: str  # ISO, UTC
    closed: str  # ISO, UTC; "" while open


@dataclass(frozen=True)
class Issue:
    number: int
    title: str
    body: str
    state: str
    reason: str
    created: str
    closed: str
    parent: int | None
    blockers: tuple[Linked, ...]
    fields: dict[str, str | int]  # the Board fields set on its card, by name
    carded: bool  # it has a card on the project's Board
    node: str = ""  # the issue's node id
    item: str = ""  # its card's id
    labels: tuple[str, ...] = ()


def body_parts(body: str) -> tuple[str, str, str]:
    """(goal, criteria, detail) of an issue body: `## Goal`, `## Acceptance criteria` (one `- ` bullet per line) and
    `## Detail` (to the end); a body with none of them is all detail. The legacy-id marker line is dropped."""
    lines = body.replace("\r\n", "\n").split("\n")
    if lines and LEGACY_MARK.fullmatch(lines[0].strip()):
        lines = lines[1:]
    heads = {"## Goal": "goal", "## Acceptance criteria": "criteria", "## Detail": "detail"}
    if not any(ln.rstrip() in heads for ln in lines):
        return "", "", "\n".join(lines).strip()
    parts: dict[str, list[str]] = {"goal": [], "criteria": [], "detail": []}
    at = ""
    for ln in lines:
        if at != "detail" and (ln.rstrip() in heads or ln.startswith("## ")):
            at = heads.get(ln.rstrip(), "")
            continue
        if at:
            parts[at].append(ln)
    criteria = [ln.removeprefix("- ") for ln in "\n".join(parts["criteria"]).strip().split("\n")]
    return "\n".join(parts["goal"]).strip(), "\n".join(criteria).strip(), "\n".join(parts["detail"]).strip()


def _local(iso: str, fmt: str) -> str:
    return datetime.fromisoformat(iso).astimezone().strftime(fmt)


def _closed(iso: str) -> str:
    """The local date it closed; empty when GitHub gives no `closedAt` (no date is made up)."""
    return _local(iso, "%Y-%m-%d") if iso else ""


def _closed_status(reason: str) -> str:
    return CLOSED_AS.get(reason, "canceled")


def _status(i: Issue) -> str:
    name = i.fields.get("Status")
    if name is None:
        return "triage" if i.state == "OPEN" else _closed_status(i.reason)
    if str(name).lower() not in STATUSES:
        raise BacklogError(f"#{i.number}: Status {name!r} is not one of fm's")
    return str(name).lower()


def to_task(i: Issue, prefix: str, legacy: Mapping[str, int]) -> Task:
    """The task the issue and its card hold; a key is set only when the issue has it, as the local file keeps them."""
    f = i.fields
    goal, criteria, detail = body_parts(i.body)
    t: Task = {
        "id": task_id(prefix, i.number, legacy),
        "title": i.title,
        "status": _status(i),
        "blocked": str(f.get("Blocked", "")),
        "detail": detail,
        "priority": str(f.get("Priority", "none")),
        "created": _local(i.created, util.STAMP),
    }
    if i.closed:
        t["closed"] = _closed(i.closed)
    if goal or criteria:
        t["acceptance"] = {"goal": goal, "criteria": criteria}
    for key, name in TEXTS:
        if name in f:
            t[key] = str(f[name])
    if i.parent is not None:
        t["parent"] = task_id(prefix, i.parent, legacy)
    if i.blockers:
        t["blocked_by"] = [task_id(prefix, b.number, legacy) for b in i.blockers]
    if "Lens" in f:
        t["chain"] = {"lens": str(f["Lens"]), "max_steps": int(f.get("Max steps", 0)), "max_lines": int(f.get("Max lines", 0))}
    return t


def with_old_blockers(t: Task, old: Mapping[str, Task]) -> Task:
    """The task with the blockers its old-file task (same id) has that are closed there, after GitHub's: a migrated task's
    closed blockers stay in the old file (DESIGN.md «Every key of a task», `blocked_by`)."""
    was = old.get(t["id"]) or {}
    have = list(t.get("blocked_by") or [])
    if extra := [x for x in was.get("blocked_by", []) if x not in have and (old.get(x) or {}).get("status") in CLOSED]:
        return {**t, "blocked_by": have + extra}
    return t


def without_old_blockers(t: Task, old: Mapping[str, Task]) -> Task:
    """The task with only the blockers that can be issues: those closed in the old file are none, so a write leaves them."""
    kept = [x for x in t.get("blocked_by", []) if (old.get(x) or {}).get("status") not in CLOSED]
    out = {k: v for k, v in t.items() if k != "blocked_by"}
    return {**out, "blocked_by": kept} if kept else out


def stub(b: Linked, prefix: str, legacy: Mapping[str, int]) -> Task:
    """A closed blocker as a task, so a task's blockers read as done or closed undone."""
    return {
        "id": task_id(prefix, b.number, legacy),
        "title": b.title,
        "status": _closed_status(b.reason),
        "detail": "",
        "priority": "none",
        "blocked": "",
        "created": _local(b.created, util.STAMP),
        "closed": _closed(b.closed),
    }


def fields_of(t: Task) -> dict[str, str | int]:
    """The Board fields the task sets, by name: what `to_task` reads back (unset: priority none, not blocked, no key)."""
    out: dict[str, str | int] = {"Status": board.STATUS[STATUSES.index(t["status"])]}
    if (p := t.get("priority", "none")) != "none":
        out["Priority"] = str(p)
    if b := t.get("blocked"):
        out["Blocked"] = str(b)
    for key, name in TEXTS:
        if v := t.get(key):
            out[name] = str(v)
    if c := t.get("chain"):
        out |= {"Lens": str(c["lens"]), "Max steps": int(c["max_steps"]), "Max lines": int(c["max_lines"])}
    return out


def body_of(t: Task, old: str) -> str:
    """The issue body of the task: `## Goal`, `## Acceptance criteria` (a `- ` bullet per line), `## Detail`, each only when
    set; the old body's legacy-id line stays first. `body_parts` reads the task's three texts back."""
    acceptance: Acceptance = t.get("acceptance") or {}
    first = old.replace("\r\n", "\n").split("\n")[0]
    parts = [first] if LEGACY_MARK.fullmatch(first.strip()) else []
    if goal := acceptance.get("goal", "").strip():
        parts.append(f"## Goal\n{goal}")
    if criteria := acceptance.get("criteria", "").strip():
        parts.append("## Acceptance criteria\n" + "\n".join(f"- {ln}" if ln.strip() else "" for ln in criteria.split("\n")))
    if detail := str(t.get("detail", "")).strip():
        parts.append(f"## Detail\n{detail}")
    return "\n\n".join(parts)


def split(t: Task) -> tuple[Task, Task]:
    """(the part of the task GitHub holds, the local part): `acceptance`'s goal and criteria go to GitHub, its other keys stay local."""
    on, local = {k: v for k, v in t.items() if k in MAPPED}, {k: v for k, v in t.items() if k not in MAPPED}
    acceptance = dict(on.pop("acceptance", None) or {})
    if shown := {k: acceptance.pop(k) for k in SHOWN if k in acceptance}:
        on["acceptance"] = shown
    if acceptance:
        local["acceptance"] = acceptance
    return on, local


def joined(t: Task, local: Task) -> Task:
    """The task with its local part (the inverse of `split`)."""
    out = {**t, **{k: v for k, v in local.items() if k != "acceptance"}}
    if extra := local.get("acceptance"):
        out["acceptance"] = {**(t.get("acceptance") or {}), **extra}
    return out


def clean(t: Task) -> Task:
    """The task with ANSI escape sequences and C0 controls but tab and newline dropped from every text: GitHub keeps ESC as
    `^[`, so the write and its read-back compare this task."""

    def one(v: object) -> object:
        if isinstance(v, str):
            return CONTROL.sub("", v)
        if isinstance(v, dict):
            return {k: one(x) for k, x in cast(dict[str, object], v).items()}
        if isinstance(v, list):
            return [one(x) for x in cast(list[object], v)]
        return v

    return {k: one(v) for k, v in t.items()}


def facets(t: Task) -> dict[str, object]:
    """What a write sets on GitHub, by the name an error gives it: title, body, each Board field, parent, blockers."""
    return {
        "title": t.get("title", ""),
        "body": body_of(t, ""),
        **fields_of(t),
        "parent": t.get("parent") or "",
        "blocked_by": sorted(t.get("blocked_by") or []),
    }


def stuck(want: Task, got: Task) -> list[str]:
    """The names whose value differs between two tasks (after a write: what did not stick)."""
    a, b = facets(want), facets(got)
    return [n for n in dict.fromkeys([*a, *b]) if a.get(n) != b.get(n)]
