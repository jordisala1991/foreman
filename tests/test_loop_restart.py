"""A loop's start kills the test command a previous loop left running, and main's tests run again (fake repo)."""

import json
import os
import subprocess
from dataclasses import asdict
from pathlib import Path

from fakerepo import FakeRepo
from helpers import Env
from test_proc_groups import gone

from foreman import proc, util
from foreman.loop import tick


def test_a_restart_kills_what_the_last_loop_left_and_the_check_reruns(fake_git: FakeRepo):
    e = Env(test="true", repo=fake_git)
    left = subprocess.Popen(["sleep", "30"], start_new_session=True)
    util.write_json(e.p.groups, [asdict(proc.Group(left.pid, proc.started(left.pid), os.getpid() + 1))])
    tick.forever([str(e.home)], once=True)
    assert gone(left.pid)
    left.wait()
    (row,) = util.read_jsonl(e.p.events)
    assert row["task"] is None and str(left.pid) in row["text"]
    assert json.loads((e.home / "state/ci.json").read_text())["result"] == "pass"  # run after the kill, not a fail
    assert not Path(e.p.groups).read_text().strip("[]\n ")
