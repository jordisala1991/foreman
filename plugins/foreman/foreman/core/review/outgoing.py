"""Public mode's rules for what leaves for the platform (DESIGN.md «GitHub provider»): a branch name that names no task,
and the scan every outgoing text passes. Pure: no I/O."""

import hashlib
import re


def branch(prefix: str, title: str, tid: str) -> str:
    """`prefix` + a slug of the title + a 3-letter tag of the task id: the same task always gets the same name, two
    tasks of one title get two (letters only, so the tag never reads as an id)."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40].strip("-")
    tag = "".join(chr(97 + b % 26) for b in hashlib.sha1(tid.encode()).digest()[:3])
    return f"{prefix}{slug}-{tag}"


def leak(text: str, prefix: str, home: str) -> str:
    """The first line of `text` that names a task id (`PREFIX-<n>`, any case) or a local path (`/Users/`, the home
    folder `home`); "" when none does."""
    task = re.compile(rf"\b{re.escape(prefix)}-\d+\b", re.IGNORECASE)
    return next((ln for ln in text.splitlines() if task.search(ln) or "/Users/" in ln or home in ln), "")


def note(line: str) -> str:
    """What the agent is told when a commit message of its branch stops the push."""
    return (
        f"Public mode: your branch cannot go out: a commit message has «{line}», a task ID or a local path. Reword that "
        "commit (amend or rebase, or reset --soft and commit again), run the tests, and run `foreman done` again."
    )
