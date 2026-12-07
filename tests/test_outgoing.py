"""Public mode's pure rules (core/review/outgoing.py): the branch name that names no task, and the leak scan."""

import re

import pytest

from foreman.core.review import outgoing

HOME = "/home/someone"


class TestBranch:
    def test_slug_of_the_title_and_a_letter_tag(self):
        b = outgoing.branch("foreman/", "Add retry to uploads!", "TY-1")
        assert re.fullmatch(r"foreman/add-retry-to-uploads-[a-z]{3}", b)
        assert "ty-1" not in b

    def test_same_task_same_branch_other_task_other_branch(self):
        assert outgoing.branch("f/", "Same title", "TY-1") == outgoing.branch("f/", "Same title", "TY-1")
        assert outgoing.branch("f/", "Same title", "TY-1") != outgoing.branch("f/", "Same title", "TY-2")

    def test_a_long_title_is_cut(self):
        b = outgoing.branch("f/", "word " * 30, "TY-1")
        assert len(b) <= len("f/") + 40 + 4
        assert "--" not in b


class TestLeak:
    @pytest.mark.parametrize("text", ["TY-12", "fix ty-12 now", "see /Users/x/y", f"log at {HOME}/a.txt", "ok\nMerge TY-3: x"])
    def test_hits(self, text: str):
        assert outgoing.leak(text, "TY", HOME)

    @pytest.mark.parametrize("text", ["v0.2.0", "Release v0.2.0, see https://example.com/notes", "https://example.com/TY", "CITY-5x", "TY-", ""])
    def test_passes(self, text: str):
        assert outgoing.leak(text, "TY", HOME) == ""

    def test_the_hit_is_the_offending_line(self):
        assert outgoing.leak("Add retry\n\nfor TY-1 as asked", "TY", HOME) == "for TY-1 as asked"
        assert "for TY-1 as asked" in outgoing.note("for TY-1 as asked")
