import os
import sys
import time
from pathlib import Path

import pytest

from foreman import proc


class TestRun:
    def test_a_result_has_the_code_and_both_outputs(self):
        r = proc.run([sys.executable, "-c", "import sys; print('o'); print('e', file=sys.stderr); sys.exit(3)"])
        assert r == proc.Result(3, "o\n", "e\n")

    def test_input_cwd_and_env_reach_the_program(self):
        r = proc.run([sys.executable, "-c", "import os, sys; print(sys.stdin.read(), os.getcwd(), os.environ['X'])"], input="hi", cwd=Path("/"), env={"X": "1"})
        assert r.out.split() == ["hi", "/", "1"]

    def test_a_missing_program_is_a_clear_proc_error(self):
        with pytest.raises(proc.ProcError, match="no-such-program-fm --x: could not start") as c:
            proc.run(["no-such-program-fm", "--x"])
        assert not c.value.timed_out

    def test_a_timeout_is_a_proc_error_that_says_so(self):
        with pytest.raises(proc.ProcError, match="timed out after 0.001s") as c:  # over at once: no real wait, the program is killed
            proc.run([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.001)
        assert c.value.timed_out


class TestRunAllowing:
    def test_the_allowance_extends_the_limit(self):
        r = proc.run_allowing([sys.executable, "-c", "import time; time.sleep(2)"], lambda: 3.0)
        assert r.code == 0

    def test_a_timeout_kills_the_children_too(self, tmp_path: Path):
        pid_file = tmp_path / "pid"
        with pytest.raises(proc.ProcError, match="timed out after 0.5s"):
            proc.run_allowing(["sh", "-c", f"sleep 30 & echo $! > {pid_file}; wait"], lambda: 0.5)
        pid = int(pid_file.read_text())
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        pytest.fail("the child of the killed program is still running")

    def test_a_limit_that_raises_kills_the_program_too(self, tmp_path: Path):
        pid_file = tmp_path / "pid"

        def limit() -> float:
            raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            proc.run_allowing(["sh", "-c", f"echo $$ > {pid_file}; sleep 30"], limit)
        pid = int(pid_file.read_text())
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        pytest.fail("the program of the interrupted call is still running")


class TestRunJson:
    def test_json_output_is_parsed_whatever_the_exit_code(self):
        assert proc.run_json([sys.executable, "-c", "print('[1, {\"a\": 2}]')"]) == [1, {"a": 2}]

    def test_output_that_is_not_json_is_a_proc_error(self):
        with pytest.raises(proc.ProcError, match="not JSON"):
            proc.run_json([sys.executable, "-c", "print('oops')"])
