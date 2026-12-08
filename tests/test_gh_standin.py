"""The `gh` stand-in of live proofs (tests/ghstandin.py): FakeGh behind a script that keeps its state in one JSON file, so
two processes share it; a call FakeGh does not model exits 2 and leaves the file as it was."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fakegh import FakeGh, board_env
from helpers import PLUGIN, ROOT, fm

from foreman import proc

SCRIPT = ROOT / "tests/ghstandin.py"


def stand_in(state: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(PLUGIN)}
    return subprocess.run([sys.executable, str(SCRIPT), str(state), *args], capture_output=True, text=True, timeout=60, env=env)


def test_dump_then_load_gives_the_same_state():
    g = FakeGh()
    g.add(5, title="x", labels=["a"], fields={"Status": "Ready"}, blockers=[4])
    g.labels = {"l"}
    g.prs = {7}
    h = FakeGh()
    h.load(json.loads(json.dumps(g.dump())))
    assert h.issues == g.issues
    assert h.labels == {"l"}
    assert h.prs == {7}
    assert h.fields == g.fields
    assert h.workflows == g.workflows


def test_add_then_list_in_two_processes_keep_the_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    e = board_env()
    fake = FakeGh()
    monkeypatch.setattr(proc, "run", fake)
    fm(e.home, "backlog", "setup")
    state = tmp_path / "st.json"
    state.write_text(json.dumps(fake.dump()))
    gh = tmp_path / "bin/gh"
    gh.parent.mkdir()
    gh.write_text(f'#!/bin/sh\nexec {sys.executable} {SCRIPT} {state} "$@"\n')
    gh.chmod(0o755)
    env = {**os.environ, "PATH": f"{gh.parent}{os.pathsep}{os.environ['PATH']}", "PYTHONPATH": str(PLUGIN)}

    def foreman(*args: str) -> str:
        r = subprocess.run([sys.executable, str(PLUGIN / "bin/foreman"), "--home", str(e.home), *args], capture_output=True, text=True, timeout=60, env=env)
        assert r.returncode == 0, r.stderr
        return r.stdout

    assert foreman("add", "kept", "--criteria", "c").strip() == "TY-1"
    line = next(x for x in foreman("list").splitlines() if x.startswith("TY-1 "))
    assert line.endswith("kept")


def test_an_unmodelled_call_is_refused_and_the_state_stays_equal(tmp_path: Path):
    state = tmp_path / "st.json"
    assert stand_in(state, "label", "create", "x").returncode == 0
    before = state.read_bytes()
    r = stand_in(state, "pr", "list")
    assert r.returncode == 2
    assert r.stderr == "gh stand-in: not modelled: gh pr list\n"
    assert state.read_bytes() == before
