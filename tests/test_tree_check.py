"""The test tree of `check.tests_at` (FN-585): a tree git left locked is cleaned, and a tree git cannot create is no test result."""

from pathlib import Path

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


def test_a_folder_of_stray_files_at_the_tree_path_is_removed():
    e = Env(test="true")
    head = git(e.repo, "rev-parse", "main").strip()
    stray = e.p.state / "trees" / "x"
    stray.mkdir(parents=True)
    (stray / "stray.txt").write_text("late")  # what a survivor of a killed test command writes: git does not know the folder
    assert check.tests_at(e.p, head, "x") == ("pass", "")


def test_a_folder_outside_state_trees_is_never_removed():
    e = Env(test="true")
    head = git(e.repo, "rev-parse", "main").strip()
    outside = e.p.state / "outside"
    outside.mkdir(parents=True)
    (e.p.state / "trees").mkdir()
    (outside / "keep.txt").write_text("mine")
    with pytest.raises(DeliveryError):
        check.tests_at(e.p, head, "../outside")
    assert (outside / "keep.txt").exists()


def test_a_registered_tree_git_could_not_remove_is_left_alone(fake_git: FakeRepo, monkeypatch: pytest.MonkeyPatch):
    e = Env(test="true", repo=fake_git)
    head = fake_git.head("main")
    tree = e.p.state / "trees" / "x"
    fake_git.add_detached(tree, head)
    (tree / "work.txt").write_text("an agent's uncommitted work")

    def refuse(path: Path | str) -> None:  # git could not remove it: the tree stays registered
        return None

    monkeypatch.setattr(fake_git, "remove_worktree", refuse)
    with pytest.raises(DeliveryError):
        check.tests_at(e.p, head, "x")
    assert (tree / "work.txt").exists()
