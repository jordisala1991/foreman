"""Public mode (`[project] public = true`; `registry.get` picks this class): the one place that says what a public repo
gets. Nothing the loop sends names a task or carries factory text: the branch is a slug of the title, the PR's title and
merge subject are the task's title, its body the goal; no report, evidence, review or close comment goes out. Every exit
(`push`, `publish`, `describe`, `merge`) first scans what would leave: a task ID or local path in the title, goal or branch
name blocks the task (`Permanent`: the owner cancels it and files it again, as a running task's title cannot be edited);
in a commit message of the branch, it is a `Leak` the agent rewords."""

from pathlib import Path

from ...core.review import describe, outgoing
from ...core.review.inline import Review
from .. import Change, Leak, Permanent, Published
from .provider import GitHub


class PublicGitHub(GitHub):
    def branch_name(self, tid: str, title: str) -> str:
        return outgoing.branch(self.p.get("project", "branch_prefix"), title, tid)

    def title(self, change: Change) -> str:
        return change.title

    def subject(self, change: Change) -> str:
        return change.title

    def gate(self, change: Change) -> None:
        """Raises when a text that would leave names a task ID or a local path (see the module)."""
        prefix, home = self.p.get("project", "prefix"), str(Path.home())
        for what, text in (("title", change.title), ("description", change.goal or change.title), ("branch name", change.branch)):
            if line := outgoing.leak(text, prefix, home):
                raise Permanent(f"public mode: the {what} has «{line}», a task ID or a local path: cancel the task and file it again without it")
        for message in self.repo.commit_messages(self.p.get("project", "main"), change.branch):
            if line := outgoing.leak(message, prefix, home):
                raise Leak(line)

    def push(self, change: Change) -> None:
        self.gate(change)
        super().push(change)

    def publish(self, change: Change, draft: bool) -> Published:
        self.gate(change)
        return super().publish(change, draft)

    def describe(self, change: Change, body: str) -> None:
        """The goal alone (`body`, the report with fm's footer, stays local)."""
        self.gate(change)
        super().describe(change, describe.wrap(change.goal or change.title))

    def merge(self, change: Change, strategy: str) -> str:
        self.gate(change)
        return super().merge(change, strategy)

    def evidence(self, change: Change, files: dict[str, Path]) -> dict[str, str]:
        return {}

    def review(self, change: Change, review: Review) -> int:
        return 0

    def close(self, change: Change, text: str) -> None:
        super().close(change, "")
