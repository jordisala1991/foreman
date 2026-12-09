"""A `gh` for live proofs: `FakeGh` (tests/fakegh.py) answers each call, and its state lives in one JSON file, so every call
is a process of its own. Called as `python ghstandin.py STATE_FILE ARGS…` (`PYTHONPATH` holds plugins/foreman) by a `gh`
wrapper first on PATH. A call FakeGh does not model prints `gh stand-in: not modelled: gh ARGS…` and exits 2, the state
file untouched."""

import json
import sys
from collections.abc import Sequence
from pathlib import Path

from fakegh import FakeGh

from foreman import util


def main(argv: Sequence[str]) -> int:
    state, args = Path(argv[0]), list(argv[1:])
    with util.file_lock(state):
        g = FakeGh()
        saved = util.read_json(state, None)
        if saved is not None:
            g.load(saved)
        try:
            r = g(["gh", *args], input=sys.stdin.read() if "--input" in args else None)
        except (AssertionError, AttributeError):
            print(f"gh stand-in: not modelled: gh {' '.join(args)}", file=sys.stderr)
            return 2
        util.write_text_atomic(state, json.dumps(g.dump()))
    sys.stdout.write(r.out)
    sys.stderr.write(r.err)
    return r.code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
