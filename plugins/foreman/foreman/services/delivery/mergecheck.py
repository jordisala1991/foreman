"""The merged check (FN-113): just before an accepted branch merges, the test command runs on it merged with main as
main is at that moment, so two branches that pass alone cannot break main together. It runs only at the merge step
(foreman/loop/queue.py, `gate_merge`), in the project's one turn for its test command (`check.tests_key`); the result goes
in the task's `check`, with `merged_with` = main's commit, not `returned` (a fail is marked when it goes back to its agent)."""

from typing import Any

from ... import util
from ...core.project.config import Project
from ...core.tasks import backlog
from ...providers import registry
from . import check, pulls


def merged_check(p: Project, tid: str) -> None:
    """Runs the tests on the branch merged with main and stores them in `check`. Nothing is stored on a conflict (the
    merge step returns it, as today) or when the branch moved meanwhile (its new head is checked first)."""
    i = backlog.get(registry.backlog(p).load(), tid)
    head = pulls.head_of(p, i["branch"])
    r = registry.repo(p)
    main_head = r.head(p.get("project", "main"))
    if r.conflicts(main_head, head):
        return
    tests, out = check.tests_at(p, main_head, tid.lower(), merge=head)
    if tests == check.INCONCLUSIVE:  # nothing stored: the merge step runs the merged check again
        backlog.event(p, tid, f"merged check inconclusive, run again: {out}")
        return
    c: dict[str, Any] = backlog.get(registry.backlog(p).load(), tid).get("check") or {}
    if c.get("head") != head:
        return
    new: dict[str, Any] = {**c, "tests": tests, "tests_output": out, "main": main_head, "merged_with": main_head, "returned": False, "at": util.now()}
    if tests == "fail":
        why = f"tests fail merged with main {main_head[:9]}, not on the branch alone [tests]"
        new = {**new, "risk": "high", "reasons": [why, *c.get("reasons", [])][:3]}
    registry.backlog(p).update(tid, check=new)
    backlog.event(p, tid, f"checked merged with main {main_head[:9]}: tests {tests}")
