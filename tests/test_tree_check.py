"""The test tree of `check.tests_at` (FN-585): a tree git left locked is cleaned, and a tree git cannot create is no test result."""

import pytest
from fakerepo import FakeRepo
from helpers import Env, git

from foreman.providers import registry
from foreman.services.delivery import check
from foreman.services.delivery.git import DeliveryError


def test_tests_run_after_a_tree_git_left_locked():
    e = Env(test="true")
    head = git(e.repo, "rev-parse", "main").strip()
    tree = e.p.state / "trees" / "x"
    registry.repo(e.p).add_detached(tree, head)
    (e.repo / ".git" / "worktrees" / "x" / "locked").write_text("initializing")  # a killed `git worktree add`
    assert check.tests_at(e.p, head, "x") == ("pass", "")


def test_a_failing_test_command_is_the_only_fail():
    e = Env(test="false")
    assert check.tests_at(e.p, git(e.repo, "rev-parse", "main").strip(), "x")[0] == "fail"


@pytest.mark.parametrize("merged", [False, True])
def test_a_tree_git_cannot_create_is_a_delivery_error(fake_git: FakeRepo, merged: bool):
    e = Env(test="true", repo=fake_git)
    head = fake_git.head("main")
    tree = e.p.state / "trees" / "x"
    tree.parent.mkdir(parents=True)
    tree.write_text("")  # in the way: the fake's add_detached raises «already exists»
    with pytest.raises(DeliveryError, match=str(tree)):
        check.tests_at(e.p, head, "x", merge=head if merged else "")
