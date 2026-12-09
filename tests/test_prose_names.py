"""A `foreman/…` path or a `foreman.x.y` module named in prose (the docs, the briefs, a docstring or comment under
foreman/) points at something in the tree: after a move, the prose that still names the old place fails (FN-178). A test the docs
cite is defined under tests/ (FN-442)."""

import ast
import io
import re
import subprocess
import tokenize
from pathlib import Path

import pytest
from helpers import ROOT

# A token like a/b.py, a/b/c.md or a/b/, not part of a longer path, a home (~/), or a `ref:` path into another project.
PATH = re.compile(r"(?<![\w./~:-])(?:[\w.-]+/)+(?:[\w.-]+\.(?:py|md)\b)?")
DOTTED = re.compile(r"(?<![\w./-])foreman(?:\.\w+)+")
# A test function or a test file named in prose (FN-442).
TEST = re.compile(r"\btest_\w+(?:\.py)?")
# A bare file name like reads.py, not part of a path, a home (~/), or a `ref:` path (FN-557).
BARE = re.compile(r"(?<![\w./~:-])[\w-]+\.py\b")
# The one name of that shape that is a file, not a module.
OUTSIDE = {"foreman.toml"}


def docs(root: Path) -> list[Path]:
    pkg = root / "plugins/foreman/foreman"
    return [root / "README.md", root / "DESIGN.md", root / "GLOSSARY.md", *(pkg / "briefs").glob("*.md"), *(pkg / "shared").rglob("*.md")]


def prose(source: str) -> list[tuple[int, str]]:
    """The comments and docstrings of a module, line by line; code strings are runtime text, not prose."""
    lines = [(t.start[0], t.string) for t in tokenize.generate_tokens(io.StringIO(source).readline) if t.type == tokenize.COMMENT]
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                lines += [(first.lineno + i, line) for i, line in enumerate(first.value.value.splitlines())]
    return lines


def module_exists(pkg: Path, name: str) -> bool:
    """foreman.a.b… resolves to a package, a module (the rest are its attributes) or a name its package's __init__ re-exports."""
    here = pkg
    for part in name.split(".")[1:]:
        if (here / part).is_dir():
            here = here / part
        elif (here / f"{part}.py").is_file():
            return True
        else:
            init = here / "__init__.py"
            return init.is_file() and part in bound(init)
    return True


def bound(init: Path) -> set[str]:
    """The names a package's __init__ binds at its top level: imports, assignments, functions and classes."""
    names: set[str] = set()
    for node in ast.parse(init.read_text()).body:
        if isinstance(node, ast.Import | ast.ImportFrom):
            names |= {(a.asname or a.name).split(".")[0] for a in node.names}
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names |= {t.id for t in targets if isinstance(t, ast.Name)}
    return names


def stale(root: Path) -> list[str]:
    pkg = root / "plugins/foreman/foreman"
    areas = {"foreman", "plugins", "tests", *(d.name for d in pkg.iterdir() if d.is_dir())}
    bases = (root, root / "plugins/foreman", pkg)
    texts = [(d, list(enumerate(d.read_text().splitlines(), 1))) for d in docs(root)]
    texts += [(f, prose(f.read_text())) for f in sorted(pkg.rglob("*.py"))]
    found: list[str] = []
    for f, lines in texts:
        where = f.relative_to(root).as_posix()
        for n, line in lines:
            for path in PATH.findall(line):
                if path.split("/")[0] in areas and not any((b / path).exists() for b in bases):
                    found.append(f"{where}:{n} {path}")
            for name in DOTTED.findall(line):
                if name not in OUTSIDE and not module_exists(pkg, name):
                    found.append(f"{where}:{n} {name}")
    return found


def stale_tests(root: Path) -> list[str]:
    """Each `test_…` function or `test_….py` file the docs name that tests/ does not define."""
    files = sorted((root / "tests").rglob("*.py"))
    defined = {f.name for f in files} | {m for f in files for m in re.findall(r"def (test_\w+)", f.read_text())}
    found: list[str] = []
    for d in docs(root):
        where = d.relative_to(root).as_posix()
        for n, line in enumerate(d.read_text().splitlines(), 1):
            found += [f"{where}:{n} {name}" for name in TEST.findall(line) if name not in defined]
    return found


def stale_files(root: Path, tracked: set[str]) -> list[str]:
    """Each bare `name.py` the docs name that no tracked file has (FN-557); `tracked` holds file basenames."""
    found: list[str] = []
    for d in docs(root):
        where = d.relative_to(root).as_posix()
        for n, line in enumerate(d.read_text().splitlines(), 1):
            found += [f"{where}:{n} {name}" for name in BARE.findall(line) if name not in tracked]
    return found


def unlisted(root: Path) -> list[str]:
    """Each module under a package of foreman/ that DESIGN.md's Architecture table does not list in its area's segment (FN-601):
    an area dir `x/y/` by the text after `` `y/`: `` up to the next ` · `; a layer dir `x/` by every row whose Package names it."""
    lines = (root / "DESIGN.md").read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("| Layer | Package"))
    rows: list[list[str]] = []
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        rows.append([c.strip() for c in line.strip("|").split(" | ")])
    pkg = root / "plugins/foreman/foreman"
    found: list[str] = []
    for d in sorted(p for p in pkg.rglob("*") if p.is_dir()):
        modules = sorted(f for f in d.glob("*.py") if f.name != "__init__.py")
        rel = d.relative_to(pkg).as_posix()
        if "/" in rel:
            marker = f"`{d.name}/`:"
            segment = " ".join(r[2].split(marker, 1)[1].split(" · ")[0] for r in rows if marker in r[2])
        else:
            segment = " ".join(r[2] for r in rows if f"foreman/{rel}/" in r[1])
        found += [f"{rel}/{f.name}" for f in modules if not re.search(rf"\b{f.stem}\b", segment)]
    return found


def test_main_has_no_stale_name():
    assert stale(ROOT) == []


def test_main_names_no_missing_test():
    assert stale_tests(ROOT) == []


def test_main_names_no_missing_file():
    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\n")
    assert stale_files(ROOT, {Path(f).name for f in files}) == []


def test_main_lists_every_module():
    assert unlisted(ROOT) == []


def tree(root: Path, rel: str, text: str) -> None:
    for f, body in [
        ("README.md", ""),
        ("DESIGN.md", ""),
        ("GLOSSARY.md", ""),
        ("plugins/foreman/foreman/__init__.py", ""),
        ("plugins/foreman/foreman/services/__init__.py", '"""The merge."""\nfrom foreman.services.lock import acquire\n'),
        ("plugins/foreman/foreman/services/lock.py", "def acquire() -> None: ...\n"),
        ("plugins/foreman/foreman/briefs/a.md", ""),
        (rel, text),
    ]:
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_text(body)


@pytest.mark.parametrize(
    ("rel", "text", "expected"),
    [
        (
            "plugins/foreman/foreman/steps/metrics.py",
            '"""See `foreman/services/agents/gone.py` (moved)."""\n',
            ["plugins/foreman/foreman/steps/metrics.py:1 foreman/services/agents/gone.py"],
        ),
        (
            "DESIGN.md",
            "x\nOld: `foreman/services/gone/old.py` and `foreman.services.gone`.\n",
            ["DESIGN.md:2 foreman/services/gone/old.py", "DESIGN.md:2 foreman.services.gone"],
        ),
        (
            "plugins/foreman/foreman/services/x.py",
            "def f() -> None:\n    pass  # see foreman.services.gone\n",
            ["plugins/foreman/foreman/services/x.py:2 foreman.services.gone"],
        ),
        (
            "plugins/foreman/foreman/briefs/b.md",
            "From `services/claude/sessions.py`.\n",
            ["plugins/foreman/foreman/briefs/b.md:1 services/claude/sessions.py"],
        ),
        ("DESIGN.md", "`foreman/services/gone/` and `foreman.services.merge`\n", ["DESIGN.md:1 foreman/services/gone/", "DESIGN.md:1 foreman.services.merge"]),
    ],
)
def test_a_stale_name_is_reported(tmp_path: Path, rel: str, text: str, expected: list[str]):
    tree(tmp_path, rel, text)
    assert stale(tmp_path) == expected


def test_a_live_or_outside_name_is_not_reported(tmp_path: Path):
    text = (
        '"""`foreman/services/lock.py`, `foreman.services.lock.acquire`, `foreman.services.acquire`, `foreman/services/`,\n'
        "`foreman.toml`, `ref:services/orca/call.py`, `.claude/settings.local.json`, `~/.config/foreman/x.md`,\n"
        '`state/loop.json`, `reports/FN-1.md`."""\n'
        'MESSAGE = "see foreman/services/gone.py and foreman.services.gone"\n'
    )
    tree(tmp_path, "plugins/foreman/foreman/services/y.py", text)
    assert stale(tmp_path) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("| x | y | f | `test_there`, `test_gone`, `test_a.py`, `test_b.py` |\n", ["DESIGN.md:1 test_gone", "DESIGN.md:1 test_b.py"]),
        ("| x | y | f | `test_there`, `tests/test_a.py` |\n", []),
    ],
)
def test_a_missing_test_is_reported(tmp_path: Path, text: str, expected: list[str]):
    tree(tmp_path, "tests/test_a.py", "def test_there(): ...\n")
    (tmp_path / "DESIGN.md").write_text(text)
    assert stale_tests(tmp_path) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("`reads.py` and `x.py`\n", ["DESIGN.md:1 reads.py"]),
        ("`x.py`, `a/b.py`, `~/c.py`, `ref:d.py`\n", []),
    ],
)
def test_a_missing_file_is_reported(tmp_path: Path, text: str, expected: list[str]):
    tree(tmp_path, "DESIGN.md", text)
    assert stale_files(tmp_path, {"x.py"}) == expected


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        ("sources, watch, `health/`: health, orca", []),
        ("sources, watch, `health/`: health", ["steps/health/orca.py"]),
        ("sources, `health/`: health, orca", ["steps/watch.py"]),
    ],
)
def test_an_unlisted_module_is_reported(tmp_path: Path, steps: str, expected: list[str]):
    for f in ["steps/__init__.py", "steps/sources.py", "steps/watch.py", "steps/health/__init__.py", "steps/health/health.py", "steps/health/orca.py"]:
        (tmp_path / "plugins/foreman/foreman" / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "plugins/foreman/foreman" / f).touch()
    table = ["| Layer | Package | Areas → modules | Responsibility |", "|---|---|---|---|", f"| steps | `foreman/steps/` | {steps} | s |"]
    (tmp_path / "DESIGN.md").write_text("\n".join([*table, "| core | `foreman/core/` | `x/`: orca | c |", "", "after"]) + "\n")
    assert unlisted(tmp_path) == expected
