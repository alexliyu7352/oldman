"""The page that tells coding agents what the framework already has names real things, and leaves no package out."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from scripts.api_index import Package, collect, public_modules

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs" / "public" / "en" / "agents" / "features.md"

# Packages a reader reaches through another one, or has no task for.
NOT_LISTED = {
    "oldman.cache.backends": "imported from oldman.cache",
    "oldman.contrib.http.backends": "chosen by MultiHttpClient",
    "oldman.mail.backends": "named in the settings",
    "oldman.runtime": "the base classes of services, which the create-service guide is about",
    "oldman.storage.backends": "named in the settings",
    "oldman.web.authentication": "configured under web.auth; its decorator is in oldman.web.auth",
    # Their guides are in the first table.
    "oldman.apps.admin": "agents/admin.md",
    "oldman.mcp": "agents/mcp.md",
}


def rows(text: str) -> list[list[str]]:
    """The cells of every table row, without headings and separators."""
    lines = [line for line in text.splitlines() if line.startswith("| ") and not line.startswith("| ---")]
    return [[cell.strip() for cell in line.strip("|").split(" | ")] for line in lines]


def heading_anchors(text: str) -> set[str]:
    """The anchors GitHub gives the headings outside code blocks."""
    anchors: set[str] = set()
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and re.match(r"#{1,6} ", line):
            title = re.sub(r"[`*]", "", line.lstrip("#").strip()).lower()
            anchors.add("".join(char for char in title if char.isalnum() or char in " -_").replace(" ", "-"))
    return anchors


def used_names(cell: str) -> list[tuple[str, str]]:
    """Each `module`: `Name`, `Name` of a cell as (module, name), the module alone with an empty name."""
    found: list[tuple[str, str]] = []
    module = ""
    for token in re.findall(r"`([^`]+)`", cell):
        if token == "oldman" or token.startswith("oldman."):
            module = token
            found.append((module, ""))
        elif module and token.isidentifier():
            found.append((module, token))
    return found


def owner(packages: list[Package], module: str) -> str:
    """The package whose page of the API index describes this module."""
    names = {package.name for package in packages}
    while module not in names:
        module = module.rpartition(".")[0]
    return module


class AgentFeaturesPageTest(unittest.TestCase):
    page = PAGE.read_text(encoding="utf-8")

    def test_every_name_on_the_page_is_public(self) -> None:
        modules = public_modules(ROOT)
        # Methods of the object named before them, which __all__ does not list.
        methods = {("oldman.providers.redis", "get_locker")}
        for cells in rows(self.page):
            for module, name in used_names(cells[1]):
                with self.subTest(need=cells[0], module=module, name=name):
                    self.assertIn(module, modules)
                    if name and (module, name) not in methods:
                        self.assertIn(name, modules[module])

    def test_every_package_is_on_the_page(self) -> None:
        packages = collect(ROOT)
        listed = {owner(packages, module) for cells in rows(self.page) for module, _name in used_names(cells[1])}

        self.assertEqual([], [package.name for package in packages if package.name not in listed | set(NOT_LISTED)])
        self.assertEqual(set(), listed & set(NOT_LISTED), "listed after all; take it out of NOT_LISTED")

    def test_every_page_and_section_it_sends_to_exists(self) -> None:
        for target in re.findall(r"\]\(([^)]+)\)", self.page):
            with self.subTest(target=target):
                path, _, anchor = target.partition("#")
                page = PAGE.parent / path
                self.assertTrue(page.is_file())
                if anchor:
                    self.assertIn(anchor, heading_anchors(page.read_text(encoding="utf-8")))

    def test_the_page_it_sends_to_explains_the_name(self) -> None:
        """An agent opens the page to learn how to use the name; one that never mentions it leaves it to guess."""
        for cells in rows(self.page):
            link = re.search(r"\]\(([^)#]+)", cells[2]) if len(cells) > 2 else None
            text = (PAGE.parent / link[1]).read_text(encoding="utf-8") if link else ""
            for module, name in used_names(cells[1]):
                with self.subTest(need=cells[0], module=module, name=name):
                    self.assertRegex(text, rf"\b{re.escape(name or module)}\b")

    def test_every_guide_is_in_each_list_of_guides(self) -> None:
        """The table goes into projects; the two entry pages give the documentation site its menu."""
        guides = {path.name for path in PAGE.parent.glob("*.md")} - {"README.md"}
        entries = (PAGE.parent / "README.md", ROOT / "docs" / "public" / "zh" / "agents" / "README.md")

        self.assertEqual(guides - {PAGE.name}, set(re.findall(r"\]\(([\w-]+\.md)\)", self.page)))
        for entry in entries:
            with self.subTest(entry=entry.relative_to(ROOT).as_posix()):
                self.assertEqual(guides, set(re.findall(r"\]\((?:https://[^)]*/en/agents/)?([\w-]+\.md)\)", entry.read_text(encoding="utf-8"))))


if __name__ == "__main__":
    unittest.main()
