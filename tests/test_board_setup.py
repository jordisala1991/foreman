"""`foreman backlog setup` (providers/github/board.py) on a fake Board: the 9 Status options, the 10 other fields, the label,
no workflows; a second run changes nothing."""

import pytest
from fakegh import FakeGh
from helpers import Env, fm, set_backlog

from foreman.core.tasks import board


def test_setup_on_a_new_board(fake_gh: FakeGh):
    e = Env(setup=False)
    out = fm(e.home, "backlog", "setup")
    assert (
        [o["name"] for o in fake_gh.fields["Status"]["options"]]
        == list(board.STATUS)
        == ["Triage", "Backlog", "Refining", "Ready", "In progress", "In review", "Done", "Canceled", "Duplicate"]
    )
    for f in board.FIELDS[1:]:
        have = fake_gh.fields[f.name]
        assert (have["dataType"], tuple(o["name"] for o in have.get("options", []))) == (f.kind, f.options)
    assert len(board.FIELDS[1:]) == 10
    assert fake_gh.labels == {"needs-owner"}
    assert fake_gh.workflows == []
    assert out.splitlines() == [
        "Status: options replaced",
        *(f"field {f.name} created" for f in board.FIELDS[1:]),
        "label needs-owner created",
        "workflow Item closed deleted",
        "workflow Pull request merged deleted",
        "workflow Auto-close issue deleted",
    ]


def test_second_setup_changes_nothing(fake_gh: FakeGh):
    e = Env(setup=False)
    fm(e.home, "backlog", "setup")
    mutations, calls = fake_gh.mutations, len(fake_gh.calls)
    assert fm(e.home, "backlog", "setup") == "the Board and the label are already set up\n"
    assert fake_gh.mutations == mutations
    assert len(fake_gh.calls) == calls + 1  # the one read, no gh label


def test_wrong_field_type_is_refused(fake_gh: FakeGh):
    e = Env(setup=False)
    fake_gh.fields["Model"] = {"id": "F-m", "name": "Model", "dataType": "TEXT"}
    with pytest.raises(SystemExit, match="foreman: field Model is TEXT, fm needs SINGLE_SELECT"):
        fm(e.home, "backlog", "setup")
    assert fake_gh.mutations == 0 and fake_gh.labels == set()


def test_without_a_board_setup_says_so(fake_gh: FakeGh):
    e = Env(setup=False)
    set_backlog(e, None)
    with pytest.raises(SystemExit, match=r"foreman: no \[backlog\] table in foreman.toml"):
        fm(e.home, "backlog", "setup")
    assert fake_gh.calls == []


def test_a_board_without_status_is_refused(fake_gh: FakeGh):
    e = Env(setup=False)
    del fake_gh.fields["Status"]
    with pytest.raises(SystemExit, match="foreman: Board 1 of o has no Status field"):
        fm(e.home, "backlog", "setup")


def test_more_fields_than_one_page_is_refused(fake_gh: FakeGh):
    e = Env(setup=False)
    fake_gh.field_total = 51
    with pytest.raises(SystemExit, match="foreman: Board 1 of o has 51 fields: fm reads at most 50"):
        fm(e.home, "backlog", "setup")
    fake_gh.field_total, fake_gh.workflow_total = None, 51
    with pytest.raises(SystemExit, match="foreman: Board 1 of o has 51 workflows: fm reads at most 50"):
        fm(e.home, "backlog", "setup")
    assert fake_gh.mutations == 0
