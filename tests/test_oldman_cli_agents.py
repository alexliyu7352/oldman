"""`oldman agents`: the section on Oldman in a project's AGENTS.md and CLAUDE.md, and where the documentation is."""

from __future__ import annotations

import contextlib
import io
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from oldman.cli import agents
from oldman.cli._main import create_app
from oldman.cli.localization import CliLanguageState
from oldman.version import __VERSION__

OPENING, CLOSING = "<!-- >>> oldman -->\n", "<!-- <<< oldman -->\n"


def run(project: Path, *arguments: str):
    with contextlib.chdir(project):
        app = create_app(CliLanguageState(effective="en", saved=None, source="test"), definitions={})
        return CliRunner().invoke(app, ["agents", *arguments])


class AgentsSyncTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.project = Path(directory.name).resolve()
        (self.project / "pyproject.toml").write_text("", encoding="utf-8")
        self.agents, self.claude = self.project / "AGENTS.md", self.project / "CLAUDE.md"
        self.block = f"{OPENING}{agents.oldman_section(self.project)}\n{CLOSING}"

    def suggestion(self) -> str:
        with contextlib.redirect_stdout(io.StringIO()) as output:
            agents.suggest_sync(self.project)
        return output.getvalue()

    def test_a_project_without_instruction_files_gets_both(self) -> None:
        (self.project / "apps").mkdir()

        result = run(self.project / "apps", "sync")

        self.assertEqual(0, result.exit_code, result.output)
        self.assertEqual(self.block, self.agents.read_text(encoding="utf-8"))
        self.assertEqual("@AGENTS.md\n", self.claude.read_text(encoding="utf-8"))
        self.assertEqual(f"Wrote {self.agents}\nWrote {self.claude}\n", result.output)
        self.assertEqual(f"{self.agents} is up to date\n", run(self.project, "sync").output)

    def test_the_projects_own_text_stays_and_an_old_section_is_replaced_in_place(self) -> None:
        self.agents.write_bytes(b"# Ours\r\n\r\n<!-- >>> oldman -->\r\nold\r\n<!-- <<< oldman -->\r\n\r\nlast rule")

        self.assertEqual(0, run(self.project, "sync").exit_code)

        block = self.block.replace("\n", "\r\n").encode()
        self.assertEqual(b"# Ours\r\n\r\n" + block + b"\r\nlast rule", self.agents.read_bytes())
        self.assertFalse(self.claude.exists())
        self.assertEqual("", self.suggestion())

    def test_which_files_get_the_section(self) -> None:
        def independent() -> None:
            self.agents.write_text("a\n")
            self.claude.write_text("Mail alex@AGENTS.mdx.org about it.\n")

        def imported() -> None:
            self.agents.write_text("a\n")
            self.claude.write_text("Notes\n\n@AGENTS.md\n")

        def linked() -> None:
            self.agents.write_text("a\n")
            self.claude.symlink_to("AGENTS.md")

        def linked_the_other_way() -> None:
            self.claude.write_text("a\n")
            self.agents.symlink_to("CLAUDE.md")

        def link_without_target() -> None:
            self.claude.symlink_to("AGENTS.md")

        cases = (
            (independent, ["AGENTS.md", "CLAUDE.md"]),
            (imported, ["AGENTS.md"]),
            (linked, ["AGENTS.md"]),
            (linked_the_other_way, ["AGENTS.md"]),
            (link_without_target, ["AGENTS.md"]),
            (lambda: self.claude.write_text("a\n"), ["CLAUDE.md"]),
            (lambda: self.agents.write_text("a\n"), ["AGENTS.md"]),
        )
        for prepare, expected in cases:
            with self.subTest(getattr(prepare, "__name__", "")):
                self.agents.unlink(missing_ok=True)
                self.claude.unlink(missing_ok=True)
                prepare()
                links = {path.name: path.is_symlink() for path in (self.agents, self.claude)}

                written = dict(agents.sync_instructions(self.project))

                self.assertEqual(expected, [path.name for path in written])
                self.assertTrue(all(written.values()))
                self.assertEqual(links, {path.name: path.is_symlink() for path in (self.agents, self.claude)})
                self.assertEqual("", self.suggestion())

    def test_damaged_markers_stop_the_command_and_leave_the_file(self) -> None:
        text = f"# Ours\n{OPENING}old\nours too\n"
        self.agents.write_text(text, encoding="utf-8")

        result = run(self.project, "sync")

        self.assertEqual(2, result.exit_code)
        self.assertIn(str(self.agents), result.output)
        self.assertEqual(text, self.agents.read_text(encoding="utf-8"))

    def test_a_damaged_file_does_not_hide_that_the_other_was_written(self) -> None:
        self.agents.write_text("# Ours\n", encoding="utf-8")
        self.claude.write_text(f"{OPENING}old\n", encoding="utf-8")

        result = run(self.project, "sync")

        self.assertEqual(2, result.exit_code)
        self.assertIn(f"Wrote {self.agents}\n", result.output)
        self.assertIn(f"{self.claude} needs one line", result.output)
        self.assertEqual(f"{OPENING}old\n", self.claude.read_text(encoding="utf-8"))

    def test_a_reformatted_section_is_still_the_current_one(self) -> None:
        """Markdown formatters pad table cells and wrap lines; the reminder must not come back for that."""
        text = self.block.replace(" | ", "   |   ").replace("from Oldman", "from\n  Oldman")
        self.assertNotEqual(self.block, text)
        self.agents.write_text(text, encoding="utf-8")

        self.assertEqual("", self.suggestion())

    def test_other_commands_suggest_it_when_the_section_is_missing_or_old(self) -> None:
        self.assertIn("in AGENTS.md. `uv run oldman agents sync`", self.suggestion())

        self.claude.write_text(self.block.replace(f"Oldman {__VERSION__}", "Oldman 0.1.0"), encoding="utf-8")
        (self.project / "run.sh").write_text('exec "$PROJECT_DIR/.venv/bin/oldman" "$@"\n', encoding="utf-8")
        self.assertIn("in CLAUDE.md. `./run.sh agents sync`", self.suggestion())

        # A reminder never fails the command that prints it.
        self.claude.write_bytes(b"\xff\xfe")
        self.assertEqual("", self.suggestion())

    def test_a_new_migration_brings_the_suggestion(self) -> None:
        from oldman.db.migrations import commands

        generated = type("Generated", (), {"app_label": "shop", "revision": "0001", "path": "0001.py"})()
        app = create_app(CliLanguageState(effective="en", saved=None, source="test"), definitions={})
        with contextlib.chdir(self.project), patch("oldman.cli.database._execute", return_value=generated), patch.object(commands, "makemigrations"):
            result = CliRunner().invoke(app, ["db", "makemigrations"])

        self.assertEqual(0, result.exit_code, result.output)
        self.assertIn("agents sync", result.output)


class DocumentationTest(unittest.TestCase):
    def test_docs_prints_the_directory_and_the_section_names_pages_in_it(self) -> None:
        directory = Path(run(Path.cwd(), "docs").output.strip())
        self.assertTrue((directory / "api" / "README.md").is_file())

        section = agents.oldman_section(Path("/nonexistent"))
        self.assertNotIn("](", section)
        pages = re.findall(r"`([\w-]+/[\w./-]+\.md)(?:#[\w-]+)?`", section)
        self.assertGreater(len(pages), 40)
        for page in pages:
            with self.subTest(page):
                self.assertTrue((directory / page).is_file())

    def test_the_installed_documentation_comes_before_a_checkouts(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            package = Path(temporary_directory).resolve() / "site-packages" / "oldman"
            with patch.object(agents, "__file__", str(package / "cli" / "agents.py")):
                self.assertEqual(package.parent / "docs" / "public" / "en", agents.documentation_directory())
                (package / "docs").mkdir(parents=True)
                self.assertEqual(package / "docs", agents.documentation_directory())


if __name__ == "__main__":
    unittest.main()
