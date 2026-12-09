"""The `[backlog]` table of foreman.toml (core/project/backlog_table.py): a home without it is a ProjectError."""

import tomllib
from pathlib import Path

import pytest
from helpers import Env, set_backlog

from foreman.core.project.backlog_table import Board, parse, table
from foreman.core.project.config import Project, ProjectError


def with_table(e: Env, table: str) -> Project:
    set_backlog(e, f"[backlog]\n{table}\n")
    return e.p


def test_no_table_is_a_project_error(tmp_path: Path):
    with pytest.raises(ProjectError, match=r"\[backlog\]"):
        set_backlog(Env(), "")
    with pytest.raises(ProjectError, match=r"\[backlog\]"):
        Project.load(tmp_path)


def test_the_board():
    assert with_table(Env(), 'kind = "github"\nrepo = "o/r"\nproject = 3').board == Board("o/r", "o", 3)
    assert with_table(Env(), 'kind = "github"\nrepo = "o/r"\nproject = 3\nowner = "me"').board == Board("o/r", "me", 3)


@pytest.mark.parametrize(
    ("table", "named"),
    [
        ('kind = "gitlab"\nrepo = "o/r"\nproject = 1', "kind"),
        ('kind = "github"\nrepo = "x"\nproject = 1', "repo"),
        ('kind = "github"\nrepo = "o/r"\nproject = 0', "project"),
        ('kind = "github"\nrepo = "o/r"\nproject = true', "project"),
        ('kind = "github"\nrepo = "o/r"\nproject = 1\nowner = ""', "owner"),
        ('kind = "github"\nrepo = "o/r"\nproject = 1\nfoo = 1', "foo"),
    ],
)
def test_a_bad_table_is_refused(table: str, named: str):
    with pytest.raises(ProjectError, match=named):
        with_table(Env(), table)


def test_table_parses_back():
    for b in (Board("o/r", "o", 3), Board("o/r", "someone", 3)):
        text = table(b)
        assert ("owner = " in text) == (b.owner != "o")
        assert parse(tomllib.loads(text)) == b
