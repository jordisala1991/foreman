"""The project every test builds (helpers.Env): its backlog is Board 1 of repo o/r on the test's one FakeGh, set up."""

from fakegh import FakeGh
from helpers import Env

from foreman.core.project.backlog_table import Board
from foreman.core.tasks import board
from foreman.providers import registry


def test_env_is_on_a_set_up_board(fake_gh: FakeGh):
    e = Env()
    assert e.p.board == Board("o/r", "o", 1)
    assert e.gh is fake_gh
    assert [o["name"] for o in fake_gh.fields["Status"]["options"]] == list(board.STATUS)
    assert (fake_gh.mutations, fake_gh.calls) == (0, [])  # the setup is not counted
    assert registry.backlog(e.p).add("t", criteria="c") == "TY-1"
    assert fake_gh.issues[1].title == "t"
