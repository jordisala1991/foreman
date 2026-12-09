"""fm init sets up a home (foreman.toml with its [backlog] table, instructions.md) and prints `foreman backlog setup` and the two
lines that install the plugin; it makes no links and no backlog.json. fm health warns about the links an older init made (FN-143)."""

import functools
import re
import shutil
import tempfile
from pathlib import Path

import pytest
from helpers import BACKLOG_TABLE, ROOT, fm

from foreman.core.project import plugin, registry
from foreman.core.project.backlog_table import Board
from foreman.core.project.config import Project
from foreman.steps.health import notes

SHARED_FILES = (plugin.SHARED / "instructions.md", plugin.SHARED / "skills/define-task/SKILL.md")


class TestHomeSetup:
    @pytest.fixture(autouse=True)
    def keep_request(self, request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.request = request  # for the cleanups of helpers
        monkeypatch.setenv("FOREMAN_REGISTRY", str(tmp_path / "projects.json"))  # the homes `init` registers go with the test

    def home(self) -> Path:
        d = Path(tempfile.mkdtemp(prefix="fmhome-")).resolve()
        self.request.addfinalizer(functools.partial(shutil.rmtree, d, ignore_errors=True))
        return d

    def init(self, h: Path, *flags: str) -> str:
        return fm(h, "init", "--prefix", "ZZ", "--repo", "r", *(flags or ("--backlog-repo", "o/r", "--board", "3")))

    def test_init_prints_the_two_install_lines_and_makes_no_links(self) -> None:
        h = self.home()
        out = self.init(h)
        for f in ("foreman.toml", "instructions.md"):
            assert (h / f).is_file(), f
        assert not (h / "backlog.json").exists()
        assert Project.load(h).board == Board("o/r", "o", 3)
        assert "Make the Board fm's: foreman backlog setup\n" in out
        assert not (h / ".claude").exists()
        assert not (h / "CLAUDE.md").exists()
        assert not (h / ("fm" + ".toml")).exists()  # the old name, from parts for the scan
        assert "claude plugin marketplace add jordisala1991/foreman#foreman-next\nclaude plugin install foreman@foreman\n" in out
        assert "fm =" not in (h / "foreman.toml").read_text()

        (h / "instructions.md").write_text("Habla en español.\n")
        (h / "CLAUDE.md").write_text("owner\n")
        before = {f: (h / f).read_bytes() for f in ("foreman.toml", "instructions.md", "CLAUDE.md")}
        assert "claude plugin install foreman@foreman" in self.init(h)
        assert {f: (h / f).read_bytes() for f in before} == before
        assert not (h / ".claude").exists()

    def test_without_the_backlog_flags_a_new_home_is_refused_and_nothing_is_made(self) -> None:
        h = self.home() / "new"
        with pytest.raises(SystemExit, match=r"--backlog-repo OWNER/NAME and --board N"):
            fm(h, "init", "--repo", "r")
        assert not h.exists()

    @pytest.mark.parametrize(
        ("backlog_repo", "board", "message"),
        [
            ("nope", "1", '[backlog] repo is "owner/name"'),
            ("o/r", "0", "[backlog] project is the Board's number"),
            ("o/r", "abc", "[backlog] project is the Board's number"),
        ],
    )
    def test_a_bad_backlog_value_is_refused_and_nothing_is_made(self, backlog_repo: str, board: str, message: str) -> None:
        h = self.home() / "new"
        with pytest.raises(SystemExit, match=re.escape(message)):
            self.init(h, "--backlog-repo", backlog_repo, "--board", board)
        assert not h.exists()

    def test_an_existing_foreman_toml_with_its_table_is_kept_and_needs_no_flags(self) -> None:
        h = self.home()
        (h / "foreman.toml").write_text('[project]\nprefix = "ZZ"\n' + BACKLOG_TABLE)  # the Verify recipe's copy
        before = (h / "foreman.toml").read_bytes()
        out = fm(h, "init", "--repo", "r")
        assert (h / "foreman.toml").read_bytes() == before
        assert "foreman backlog setup" in out

    def test_an_existing_foreman_toml_without_the_table_is_refused_and_not_registered(self) -> None:
        h = self.home()
        (h / "foreman.toml").write_text('[project]\nprefix = "ZZ"\n')
        with pytest.raises(SystemExit, match=r"\[backlog\]"):
            self.init(h)
        assert (h / "foreman.toml").read_text() == '[project]\nprefix = "ZZ"\n'
        assert h not in registry.registered()

    def test_health_names_the_old_links(self) -> None:
        h = self.home()
        self.init(h)
        p = Project.load(h)
        assert notes.old_links(p) == []
        (h / ".claude/skills").mkdir(parents=True)
        (h / ".claude/fm.md").write_text("a copy, not a link\n")
        assert notes.old_links(p) == []
        (h / ".claude/fm.md").unlink()
        (h / ".claude/fm.md").symlink_to(SHARED_FILES[0])
        (h / ".claude/skills/define-task").symlink_to(SHARED_FILES[1].parent)
        assert notes.old_links(p) == [
            "! the home still has the old link .claude/fm.md (FN-143): the plugin replaces it; delete it",
            "! the home still has the old link .claude/skills/define-task (FN-143): the plugin replaces it; delete it",
        ]
        (h / "CLAUDE.md").write_text("# x\n\n@.claude/fm.md\n")
        assert notes.old_links(p)[0].endswith("delete it, and remove the line @.claude/fm.md from CLAUDE.md")
        assert ".claude/skills/define-task (FN-143)" in fm(h, "health")
        (h / "CLAUDE.md").write_bytes(b"\xff\xfe\x00bad")
        assert len(notes.old_links(p)) == 2

    def test_health_names_old_links_in_a_repo(self) -> None:
        h = self.home()
        code = h / "code"
        (h / "foreman.toml").write_text(f'[project]\nrepo = "{code}"\n{BACKLOG_TABLE}')
        p = Project.load(h)
        code.mkdir()
        assert notes.old_links(p) == []
        (code / ".claude/skills").mkdir(parents=True)
        (code / ".claude/fm.md").write_text("a copy, not a link\n")
        (code / ".claude/skills/define-task").mkdir()
        assert notes.old_links(p) == []
        (code / ".claude/fm.md").unlink()
        (code / ".claude/skills/define-task").rmdir()
        (code / ".claude/fm.md").symlink_to(SHARED_FILES[0])
        (code / ".claude/skills/define-task").symlink_to(SHARED_FILES[1].parent)
        (code / "CLAUDE.md").write_text("@.claude/fm.md\n")
        (h / ".claude/skills").mkdir(parents=True)
        (h / ".claude/fm.md").symlink_to(SHARED_FILES[0])
        assert notes.old_links(p) == [
            "! the home still has the old link .claude/fm.md (FN-143): the plugin replaces it; delete it",
            f"! {code} still has the old link .claude/fm.md (FN-143): the plugin replaces it; delete it",
            f"! {code} still has the old link .claude/skills/define-task (FN-143): the plugin replaces it; delete it",
        ]

    def test_shared_files_are_generic(self) -> None:
        for f in SHARED_FILES:
            text = f.read_text()
            for word in ("Jordi", "/Users/", "FN-", "ZZ", "English", "Spanish", "Catalan", *"áéíóúñ¿¡"):
                assert word not in text, f"{f.name}: {word}"
            assert set(re.findall(r"(?<!\$)\{(\w+)\}", text)) <= set(plugin.PLACEHOLDERS), f.name
            assert not re.search(r"(?<!\$)\{(?!(?:" + "|".join(plugin.PLACEHOLDERS) + r")\})[^}]*\}", text), f.name


def test_the_panels_empty_state_commands_are_ones_init_accepts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FOREMAN_REGISTRY", str(tmp_path / "projects.json"))
    js = (ROOT / "plugins/foreman/panel/dist/app.js").read_text()  # what the panel serves
    init = re.search(r"foreman init ([^`'\"\\\n]+)", js)
    setup = re.search(r"foreman backlog [^`'\"\\\n]+", js)
    assert init and setup, "the panel's empty state must print the init line and the backlog setup line"
    words = init.group(1).split()
    values = {"--repo": "r", "--prefix": "ZZ", "--backlog-repo": "o/r", "--board": "3"}
    args = [x for flag in words[::2] for x in (flag, values[flag])]  # each flag the panel prints, with a real value
    h = tmp_path / "new"
    out = fm(h, "init", *args)
    assert Project.load(h).board == Board("o/r", "o", 3)
    assert f"Make the Board fm's: {setup.group(0)}\n" in out
