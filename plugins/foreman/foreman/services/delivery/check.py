import os
import shutil
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ... import proc, util
from ...core.project.config import Project
from ...core.review import reviews
from ...core.rules import decide
from ...core.rules.risk import Facts, Plan, parse_plan, score
from ...core.tasks import backlog
from ...providers import registry
from ...providers.repo import Repo, RepoError
from .. import lock
from . import git, pulls

TAIL_LINES = 20
INCONCLUSIVE = "inconclusive"  # the test command was killed while it waited for a lock: no verdict, run again


def tests_key(p: Project) -> str:
    """The project's one turn for running its test command: branch checks, merged checks and main's tests
    (`util.start_background`), so two runs never overlap on a shared machine (a simulator)."""
    return f"{p.state}:check"


def run_tests(p: Project, cwd: Path) -> tuple[str, str]:
    """(pass | fail | none (no test command) | inconclusive (killed while waiting for a lock), the last TAIL_LINES lines of the output
    (stdout and stderr in the order written) of a failure). The budget `[merge] test_timeout_seconds` counts the command's own run:
    the waits `foreman lock` records (lock.WAITS_ENV) are added to it."""
    cmd = p.get("merge", "test")
    if not cmd:
        return "none", ""
    budget = float(p.get("merge", "test_timeout_seconds"))
    with tempfile.TemporaryDirectory() as d:
        record = Path(d) / "waits.jsonl"
        try:
            r = proc.run_allowing(
                ["sh", "-c", f"exec 2>&1\n{cmd}"],
                lambda: budget + lock.waits(record).seconds,
                cwd=cwd,
                env={**os.environ, lock.WAITS_ENV: str(record)},
                groups=p.groups,
            )
        except proc.ProcError as e:
            w = lock.waits(record)
            if not e.timed_out:
                return "fail", str(e)
            if w.waiting:
                return INCONCLUSIVE, f"the test command was still waiting for a lock when its {budget:g}s ran out"
            return "fail", f"the test command timed out after {budget:g}s of its own run (it waited {w.seconds:.0f}s for the lock)"
    if r.code == 0:
        return "pass", ""
    return "fail", "\n".join(f"{r.out}\n{r.err}".strip().splitlines()[-TAIL_LINES:])


def _clear_leftover(p: Project, r: Repo, tmp: Path) -> None:
    """Removes a folder git no longer knows as a worktree at `tmp` (stray files a killed test command's survivor wrote) so the tree can
    be made again. Only strictly inside state/trees, and never a registered worktree: otherwise nothing, and the tree's creation reports."""
    root, folder = (p.state / "trees").resolve(), tmp.resolve()
    if tmp.is_dir() and root in folder.parents and folder not in {w.resolve() for w in r.worktrees()}:
        shutil.rmtree(folder)


def tests_at(p: Project, commit: str, name: str, merge: str = "") -> tuple[str, str]:
    """`run_tests` (pass | fail | none | inconclusive) on exactly `commit` (a fresh detached worktree in state/), never on uncommitted files; with
    `merge`, on `commit` with that commit merged in. Git refusing or failing to make the tree or the merge raises DeliveryError;
    only the test command's own exit is `fail`."""
    if not p.get("merge", "test"):
        return "none", ""
    tmp = p.state / "trees" / name
    r = registry.repo(p)
    try:
        r.remove_worktree(tmp)
        _clear_leftover(p, r, tmp)
        try:
            r.add_detached(tmp, commit)
        except RepoError as e:
            raise git.DeliveryError(f"could not create the test tree {tmp}: {e}") from e
        try:
            if merge:  # a failure here is git's, not the tests': it raises
                r.merge_in_worktree(tmp, merge)
            return run_tests(p, tmp)
        finally:
            r.remove_worktree(tmp)
    except RepoError as e:  # every git failure here is a DeliveryError, as documented
        raise git.DeliveryError(str(e)) from e


def check(p: Project, tid: str, ci: str | None = None) -> dict[str, Any]:
    """Checks a task's branch and stores the result in its `check`. `ci`: the PR's CI as just read, if the caller has it."""
    d = registry.backlog(p).load()
    i = backlog.get(d, tid)
    branch = i.get("branch", "")
    main = p.get("project", "main")
    commits = pulls.commits_of(p, branch)
    head = pulls.head_of(p, branch)
    tests, out = tests_at(p, head, tid.lower())
    if tests == INCONCLUSIVE:  # nothing stored: the next tick checks again
        backlog.event(p, tid, f"tests inconclusive, checked again: {out}")
        return i.get("check") or {}
    if ci is None:
        ci = registry.get(p).ci(pulls.change_of(i, head)) if i.get("pr") else ""
    failed = registry.get(p).failed_checks(pulls.change_of(i, head)) if ci == "fail" else []
    tests = decide.tests_or_ci(tests, ci)  # no test command: the PR's CI stands in for it
    files = git.diff_stat(p, branch)
    deleted = git.deleted_files(p, branch)
    v: reviews.Review | None = i.get("review")
    review = "" if not v else "clean" if v["open"] == 0 else f"open after round {v['round']}: {v['open']}"
    conflict = git.conflicts(p, branch)
    plan = parse_plan(Path(i["plan_file"]).read_text(encoding="utf-8")) if i.get("plan_file") else Plan()
    risk, reasons = score(p, Facts(tests, review, files, deleted, conflict, commits, ci, p.publishes, plan))
    c = {
        "tests": tests,
        "tests_output": out,
        "ci": ci,
        "failed_checks": [asdict(f) for f in failed],
        "files": len(files),
        "lines": sum(f["added"] + f["deleted"] for f in files),
        "paths": [f["path"] for f in files][:30],
        "commits": commits,
        "risk": risk,
        "review": review,
        "reasons": reasons,
        "head": head,
        "main": registry.repo(p).head(main),
        "conflict": conflict,
        "at": util.now(),
    }
    registry.backlog(p).update(tid, check=c)
    backlog.event(p, tid, f"checked: tests {tests}, {c['files']} files, {c['lines']} lines, risk {risk}")
    return c
