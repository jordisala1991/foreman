"""`foreman init`: a home with foreman.toml (its `[backlog]` table too) and an empty instructions.md (the owner's own rules for
the project, given to every session in it). What already exists is never changed. The define-task skill, fm's instructions
and the foreman command reach Claude Code through the plugin `foreman@foreman`: init prints the two lines that install it."""

from pathlib import Path

from ...core.project import backlog_table
from ...core.project.config import Project, ProjectError

INSTALL = ("claude plugin marketplace add jordisala1991/foreman#foreman-next", "claude plugin install foreman@foreman")


def init(home: Path, prefix: str, repo: str, backlog_repo: str | None, board: str | None) -> list[str]:
    toml = None if (home / "foreman.toml").exists() else _new_toml(home, prefix, repo, backlog_repo, board)
    home.mkdir(parents=True, exist_ok=True)
    if toml is not None:
        (home / "foreman.toml").write_text(toml, encoding="utf-8")
    Project.load(home)  # an existing foreman.toml without [backlog] is refused here, before the home is registered
    if not (home / "instructions.md").exists():
        (home / "instructions.md").touch()  # empty: the owner writes the project's rules in it
    return [
        "Make the Board fm's: foreman backlog setup",
        "To get the define-task skill, fm's instructions and the foreman command in your Claude Code sessions, run:",
        *INSTALL,
    ]


def _new_toml(home: Path, prefix: str, repo: str, backlog_repo: str | None, board: str | None) -> str:
    """The text of a new foreman.toml; a refusal leaves nothing on disk."""
    if backlog_repo is None or board is None:
        raise ProjectError("foreman.toml does not exist: init needs --backlog-repo OWNER/NAME and --board N to write its [backlog] table")
    try:
        b = backlog_table.board({"kind": "github", "repo": backlog_repo, "project": int(board) if board.isdecimal() else board})
    except ValueError as e:
        raise ProjectError(str(e)) from None
    return (
        f'[project]\nname = "{home.name}"\nprefix = "{prefix}"\nrepo = "{repo}"\nmain = "main"\n\n'
        '[agents]\nslots = 2\nmodel = "sonnet"\neffort = "medium"\n'
        'planning_model = "sonnet"\nplanning_effort = "high"\nreview_model = "sonnet"\nreview_effort = "high"\n\n'
        '[merge]\nautonomy = "manual"  # manual | low | medium\nprovider = "local"\nstrategy = "squash"  # squash | merge\ntest = ""\n' + backlog_table.table(b)
    )
