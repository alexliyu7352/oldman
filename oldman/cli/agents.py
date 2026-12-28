"""What a project's AGENTS.md and CLAUDE.md say about Oldman, and where the installed documentation is.

内容来自文档里的 `agents/features.md`，只有这一份：`oldman agents sync` 把它写进项目的指令文件，`startproject`
生成的 AGENTS.md 用同一个函数。只写两行标记之间的部分，标记以外属于项目，逐字节不动。
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator
from pathlib import Path

import typer

from oldman.i18n import gettext

#: The marker lines are `<!-- >>> oldman -->` and `<!-- <<< oldman -->`.
MARKER = "oldman"

_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_IMPORTS_AGENTS = re.compile(r"(?:^|\s)@(?:\./)?AGENTS\.md\b", re.MULTILINE)

_INTRODUCTION = """## Oldman

This project is built on the Oldman framework (Python package `oldman`). The documentation of the installed version comes
with the package: `{command} agents docs` prints its directory, usually `.venv/lib/python3.*/site-packages/oldman/docs`.
Every page named here is a path in that directory. Read and search the pages there; the web may describe another version.

- Do not guess module paths, class names or attributes. Look up every `oldman` import in `api/README.md`, then open the
  package's page.
- When the installed version has changed ({origin}), read the release notes of every version
  in between (https://github.com/alexliyu7352/oldman/releases), check the code that uses what changed, and then bring
  this section up to date with `{command} agents sync`.
- That command replaces everything between the two marker lines. The project's own notes belong outside them.
"""


def documentation_directory() -> Path:
    """The English documentation of the running version: inside the package, or in the checkout it runs from."""
    package = Path(__file__).resolve().parents[1]
    installed = package / "docs"
    return installed if installed.is_dir() else package.parent / "docs" / "public" / "en"


def command_prefix(project_root: Path) -> str:
    """How this project runs the oldman command."""
    script = project_root / "run.sh"
    return "./run.sh" if script.is_file() and "oldman" in script.read_text(encoding="utf-8") else "uv run oldman"


def _page_path(link: re.Match[str]) -> str:
    """A link of the page as the path below the documentation directory, with its text when that says more."""
    text, target = link.groups()
    path = posixpath.normpath(posixpath.join("agents", target))
    return f"`{path}`" if text == posixpath.basename(path.partition("#")[0]) else f"{text} (`{path}`)"


def section_origin() -> str:
    """The words in the section that name the version it was written from."""
    from oldman.version import __VERSION__

    return f"this section is from Oldman {__VERSION__}"


def oldman_section(project_root: Path) -> str:
    """The text between the markers: how to read the documentation, then the tables of `agents/features.md`."""
    page = (documentation_directory() / "agents" / "features.md").read_text(encoding="utf-8")
    _title, _, body = page.partition("\n")
    features = _LINK.sub(_page_path, body).replace("\n## ", "\n### ")
    introduction = _INTRODUCTION.format(command=command_prefix(project_root), origin=section_origin())
    return f"{introduction}\n### Before you write anything\n\n{features.strip()}"


def instruction_files(project_root: Path) -> list[Path]:
    """The files that need the section: AGENTS.md, CLAUDE.md, or both when they are independent.

    CLAUDE.md 是指向 AGENTS.md 的符号链接，或者用 `@AGENTS.md` 引入它时，只写 AGENTS.md。两个都没有时用 AGENTS.md。
    """
    agents, claude = project_root / "AGENTS.md", project_root / "CLAUDE.md"
    if not claude.exists():
        return [agents]
    if not agents.exists():
        return [claude]
    if claude.samefile(agents) or _IMPORTS_AGENTS.search(claude.read_text(encoding="utf-8")):
        return [agents]
    return [agents, claude]


def sync_instructions(project_root: Path) -> Iterator[tuple[Path, bool]]:
    """Write the section into the project's instruction files, one by one; yields each file and whether it changed.

    项目一个指令文件都没有时，新建 AGENTS.md 和只有一行 `@AGENTS.md` 的 CLAUDE.md。某个文件的标记损坏时抛出
    ValueError，那个文件不动；在它之前写好的已经交给调用方报告过。
    """
    from oldman.ops import edit_marked_block

    section = oldman_section(project_root)
    claude = project_root / "CLAUDE.md"
    is_new = not claude.exists() and not (project_root / "AGENTS.md").exists()
    for path in instruction_files(project_root):
        yield path, edit_marked_block(path, MARKER, section, follow_symlinks=True, comment="<!--", comment_end=" -->")
    if is_new and not claude.exists():
        claude.write_text("@AGENTS.md\n", encoding="utf-8")
        yield claude, True


def suggest_sync(project_root: Path) -> None:
    """Print one line when the instruction files lack the section of the running version.

    只认段落里写的版本，不比对全文：项目的格式化工具会重排表格。这只是附带的提醒，文件读不了时什么都不说，
    不能让调用它的命令失败。
    """
    origin = section_origin()
    try:
        files = instruction_files(project_root)
        outdated = [path.name for path in files if not (path.is_file() and origin in " ".join(path.read_text(encoding="utf-8").split()))]
        command = command_prefix(project_root)
    except (OSError, ValueError):
        return
    if outdated:
        typer.echo(
            gettext(
                "No section on this version of Oldman in %(files)s. `%(command)s agents sync` writes it and changes nothing "
                "else in the file. Coding agents: ask the user before you run it.",
                files=", ".join(outdated),
                command=command,
            )
        )
