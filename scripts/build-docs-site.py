#!/usr/bin/env python3
"""Assemble the documentation site's content from `docs/public/<language>/`, and check the built site.

The repository keeps one directory per language, so both are readable on GitHub at a
sane path. Starlight wants something else: one content tree with a directory per locale,
a title in each page's frontmatter, and links that name the published address. This
script is the adapter, so neither the repository layout nor the pages follow Starlight.

Every locale's tree is **complete**: its own file when it exists, the other language's
file when it does not. No link can lead to a page that one language lacks.

Traditional Chinese has no directory of its own. It is the Simplified tree, and the
Simplified interface strings, run through OpenCC with Taiwan vocabulary. Nothing of it
is committed, so it cannot fall behind the Simplified pages.

Usage:
    build-docs-site.py check     report gaps and stale translations; exit 1 if any
    build-docs-site.py stage     assemble the site's content, reporting gaps without failing
    build-docs-site.py verify    look for links and anchors in website/dist that lead nowhere
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from posixpath import dirname, join, normpath
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit

ROOT = Path(__file__).resolve().parents[1]
PUBLIC_DOCS = ROOT / "docs" / "public"
WEBSITE = ROOT / "website"

#: Staged content, the sidebar and the interface strings; the first two are not committed.
CONTENT = WEBSITE / "src" / "content" / "docs"
SIDEBAR = WEBSITE / "src" / "sidebar.json"
STRINGS = WEBSITE / "src" / "i18n"
DIST = WEBSITE / "dist"
REPOSITORY = "https://github.com/alexliyu7352/oldman"

#: Languages with a directory in docs/public, the site's default one first.
LANGUAGES = ("en", "zh")
DEFAULT_LANGUAGE = "en"
#: Language a missing file falls back to. Documents are authored in Chinese and
#: translated, so an untranslated page shows Chinese rather than disappearing.
FALLBACK_LANGUAGE = "zh"


@dataclass(frozen=True)
class Locale:
    """One language of the site: where its pages come from and where they are published."""

    #: Directory of the locale's pages and first part of their address; empty for the default language.
    path: str
    #: Name of its interface strings in website/src/i18n.
    strings: str
    #: Language tag of the pages; Starlight has its own interface strings under these tags.
    tag: str
    language: str
    #: OpenCC configuration when the locale is converted. s2twp converts characters and
    #: phrases to Taiwan usage: 函数 -> 函式, 数据 -> 資料, 线程 -> 執行緒.
    conversion: str | None = None


LOCALES = (
    Locale("", "en", "en", "en"),
    Locale("zh-Hans", "zh-Hans", "zh-CN", "zh"),
    Locale("zh-Hant", "zh-Hant", "zh-TW", "zh", "s2twp"),
)

#: Every page is published below this path; the home page is the site's own.
DOCS = "docs"
#: Has a sidebar to itself (website/src/plugins/route-data.ts), so the README above it need not list it.
API = "api"
#: Directories whose sidebar name is an interface string; any other uses the title of its README.
SECTION_LABELS = {
    "users": "home.guides.users.title",
    "developers": "home.guides.developers.title",
    "agents": "home.guides.agents.title",
    API: "home.guides.api.title",
}

#: The longest name that stays on one line of the sidebar in a window 1440 pixels wide; a Chinese character counts as two.
NAME_WIDTH = 27

FENCE = re.compile(r"^\s*(```|~~~)")
#: A code span, or the target of a Markdown link (`](target`).
CODE_OR_LINK_TARGET = re.compile(r"(`+).+?\1|\]\(([^)\s]+)")
URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
#: A link to a Markdown file: its words, and its target without the anchor.
LINK = re.compile(r"\[([^\]]+)\]\(([^)\s#]+\.md)[^)]*\)")
#: Where GitHub shows docs/public; the language comes next.
ON_GITHUB = f"{REPOSITORY}/blob/main/{PUBLIC_DOCS.relative_to(ROOT)}/"
#: Words OpenCC's phrase tables split in the wrong place, as they come out of the conversion.
#: 这些页面从不用量词“隻”；“并”是“并且”时写“並”，只有“并发”“合并”“一并”才是“併”。
#: 所以“合併列表”“一併列出”保持原样，而“集合并发送”里的“合并”不是一个词。
CORRECTIONS = (
    (re.compile("隻"), "只"),
    (re.compile("(?<!一)(?<!(?<!集)合)併(?=發[布送]|發出(?![現錯])|吞掉|列)|(?<=，)併(?=為)"), "並"),
    (re.compile("合並(?=併)"), "合併"),
)
TITLE = re.compile(r"^#\s+(.+)$")
#: What a page's description leaves out: link targets, and the marks of code and emphasis.
MARKUP = re.compile(r"\]\([^)]*\)|[\[`*]")
#: A block of code, from its first line to its last.
CODE_BLOCK = re.compile(r"^ *(```|~~~).*\n(?:.*\n)*? *\1 *$", re.MULTILINE)


def source_files(language: str) -> dict[str, Path]:
    """Every Markdown file of one language, keyed by its path relative to that language."""
    base = PUBLIC_DOCS / language
    if not base.is_dir():
        return {}
    return {str(path.relative_to(base)): path for path in sorted(base.rglob("*.md"))}


def git_timestamp(path: Path) -> int:
    """Commit time of the file's last change, or 0 when git does not know it yet."""
    result = subprocess.run(
        ["git", "log", "-1", "--format=%ct", "--", str(path.relative_to(ROOT))],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    return int(result.stdout.strip() or 0)


def report(languages: dict[str, dict[str, Path]]) -> list[str]:
    """Describe what a reader of the non-authoring languages would not get.

    Two different gaps, and they fail differently: a missing translation is visible
    (the page shows the other language), a stale one is not (it reads as current).
    """
    problems: list[str] = []
    source = languages[FALLBACK_LANGUAGE]

    for language, files in languages.items():
        if language == FALLBACK_LANGUAGE:
            continue
        missing = sorted(set(source) - set(files))
        for name in missing:
            problems.append(f"missing  {language}/{name}")

        for name in sorted(set(source) & set(files)):
            if git_timestamp(source[name]) > git_timestamp(files[name]):
                problems.append(f"stale    {language}/{name}  ({FALLBACK_LANGUAGE} changed later)")

    extra = sorted(set().union(*(set(f) for f in languages.values())) - set(source))
    for name in extra:
        owner = next(lang for lang, files in languages.items() if name in files)
        problems.append(f"note     {owner}/{name} has no {FALLBACK_LANGUAGE} counterpart")

    return problems


@dataclass(frozen=True)
class Page:
    """One page of a locale, still written as in the repository."""

    source: Path
    text: str
    #: The text is in another language, because this one has no such page yet.
    borrowed: bool


def pages_of(locale: Locale, languages: dict[str, dict[str, Path]]) -> dict[str, Page]:
    """The complete tree of one locale, gaps filled from the other languages."""
    convert = converter(locale.conversion) if locale.conversion else None
    # Prefer the authoring language, then anything that has the page at all.
    order = [locale.language, FALLBACK_LANGUAGE, *languages]
    pages: dict[str, Page] = {}
    for name in sorted(set().union(*(set(files) for files in languages.values()))):
        language = next(language for language in order if name in languages[language])
        source = languages[language][name]
        text = source.read_text(encoding="utf-8")
        borrowed = language != locale.language
        # An English page shown in a converted locale has nothing to convert.
        if convert is not None and not borrowed:
            text = convert_markdown(text, convert)
        pages[name] = Page(source, text, borrowed)
    return pages


def slug(name: str) -> str:
    """The published path of a repository file: `users/admin.md` -> `docs/users/admin`."""
    path = join(DOCS, name.removesuffix(".md"))
    return path.removesuffix("/README")


def title_of(page: Page) -> str:
    """The page's first heading, without the marks of code spans."""
    for line in page.text.splitlines():
        if match := TITLE.match(line):
            return match.group(1).strip().replace("`", "")
    return page.source.stem


def description_of(text: str) -> str:
    """The first paragraph below the title, for search engines; it may begin with a code span, but is never a block of code."""
    for block in CODE_BLOCK.sub("", text).split("\n\n"):
        if re.match(r"[^\s#>|<-]", block := block.strip()):
            plain = " ".join(MARKUP.sub("", block).split())
            return plain if len(plain) <= 160 else f"{plain[:159].rstrip()}…"
    return ""


def published(name: str, pages: dict[str, Page], locale: Locale) -> str:
    """One page as Starlight reads it: frontmatter, no title of its own, links to published addresses.

    Raises ValueError for a relative link that leads to no page.
    """
    page = pages[name]

    def address(match: re.Match[str]) -> str:
        target = match.group(2)
        if target is None or target.startswith("#") or URL_SCHEME.match(target):
            return match.group(0)
        path, _, fragment = target.partition("#")
        linked = normpath(join(dirname(name), path))
        if linked not in pages:
            raise ValueError(f"{page.source.relative_to(ROOT)}: no page for the link {target!r}")
        # The headings of a page in another language are others, so their anchors do not exist.
        if fragment and page.borrowed == pages[linked].borrowed:
            return f"](/{join(locale.path, slug(linked))}#{fragment}"
        return f"](/{join(locale.path, slug(linked))}"

    lines: list[str] = []
    fenced = titled = False
    for line in page.text.splitlines(keepends=True):
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced and not titled and TITLE.match(line):
            titled = True
            continue
        lines.append(line if fenced else CODE_OR_LINK_TARGET.sub(address, line))
    body = "".join(lines).lstrip("\n")

    fields = {
        "title": title_of(page),
        "description": description_of(body),
        # The staged copy is not in the repository, so the link names the file it was made from.
        "editUrl": f"{REPOSITORY}/edit/main/{page.source.relative_to(ROOT)}",
    }
    # A JSON string is a valid YAML string.
    head = "".join(f"{key}: {json.dumps(value, ensure_ascii=False)}\n" for key, value in fields.items() if value)
    return f"---\n{head}---\n\n{body}"


def readme_entries(directory: str, text: str) -> dict[str, str]:
    """What a README lists of its own directory, in that order, with the words of the first link to each.

    文件按文件名列，子目录只列一次；指向别的目录的链接是正文里的参考，不算。
    只有另一种语言的页面，README 用它在 GitHub 上的地址链接，它也属于这个目录。
    """
    prefix = f"{directory}/" if directory else ""
    entries: dict[str, str] = {}
    for words, target in LINK.findall(text):
        if target.startswith(ON_GITHUB):
            path = target.removeprefix(ON_GITHUB).partition("/")[2]
        elif URL_SCHEME.match(target):
            continue
        else:
            path = normpath(join(directory, target))
        entry = path.removeprefix(prefix).removesuffix(".md").split("/")[0]
        if path.startswith(prefix) and entry not in ("..", "README"):
            entries.setdefault(entry, words.replace("`", ""))
    return entries


def sidebar(trees: dict[Locale, dict[str, Page]], strings: dict[str, dict[str, str]]) -> list[dict[str, Any]]:
    """The sidebar in Starlight's form: one group per directory, in the order its README lists the pages.

    The README is where a reader is told what to read first, so the order is written there
    and nowhere else, and so are the names: a page goes by the words of its link, which are
    shorter than its title. A page the README does not mention comes last, by its title, with a warning.
    Every group starts closed; Starlight opens the one that holds the current page.
    """
    default = next(locale for locale in LOCALES if locale.language == DEFAULT_LANGUAGE)
    names = sorted(trees[default])

    def labelled(label: Callable[[Locale], str]) -> dict[str, Any]:
        others = {locale.tag: label(locale) for locale in LOCALES if locale is not default}
        return {"label": label(default), "translations": others}

    def items(directory: str) -> list[dict[str, Any]]:
        prefix = f"{directory}/" if directory else ""
        present = list(dict.fromkeys(name[len(prefix) :].removesuffix(".md").split("/")[0] for name in names if name.startswith(prefix)))
        present = [entry for entry in present if entry != "README" and f"{prefix}{entry}" != API]
        links = {locale: readme_entries(directory, trees[locale][f"{prefix}README.md"].text) for locale in LOCALES}
        listed = [entry for entry in links[default] if entry in present]
        unlisted = [entry for entry in present if entry not in listed]
        if unlisted:
            print(f"note     {prefix}README.md does not list {', '.join(unlisted)}; shown last")

        def page(entry: str) -> dict[str, Any]:
            name = f"{prefix}{entry}.md"
            label = labelled(lambda locale: links[locale].get(entry) or title_of(trees[locale][name]))
            # The API pages go by module names, which cannot be shorter.
            for words in dict.fromkeys([label["label"], *label["translations"].values()]) if directory != API else ():
                if sum(2 if unicodedata.east_asian_width(character) in "WF" else 1 for character in words) > NAME_WIDTH:
                    print(f"note     {name} has a name too long for one line of the sidebar: {words}")
            return {"slug": slug(name), **label}

        return [group(f"{prefix}{entry}") if f"{prefix}{entry}/README.md" in names else page(entry) for entry in [*listed, *unlisted]]

    def group(directory: str) -> dict[str, Any]:
        key = SECTION_LABELS.get(directory)
        readme = f"{directory}/README.md"
        label = labelled(lambda locale: strings[locale.strings][key] if key else title_of(trees[locale][readme]))
        overview = {"slug": slug(readme), **labelled(lambda locale: strings[locale.strings]["nav.overview"])}
        return {**label, "collapsed": True, "items": [overview, *items(directory)]}

    return [{"slug": DOCS}, *items(""), group(API)]


def converter(configuration: str) -> Callable[[str], str]:
    """OpenCC's converter for one configuration, with our corrections. Imported here: only staging needs it."""
    import opencc

    convert = opencc.OpenCC(configuration).convert

    def corrected(text: str) -> str:
        text = convert(text)
        for wrong, right in CORRECTIONS:
            text = wrong.sub(right, text)
        return text

    return corrected


def convert_markdown(text: str, convert: Callable[[str], str]) -> str:
    """Convert a page's prose, headings and in-page anchors; leave code and URLs as written.

    Code blocks and code spans quote real source, commands and messages, so converting
    them would show code that exists nowhere. A heading's anchor is made from its
    converted text, so a relative link's `#fragment` is converted the same way to keep
    pointing at it. A link with a scheme points outside this site and stays as written.
    """
    lines: list[str] = []
    fenced = False
    for line in text.splitlines(keepends=True):
        if FENCE.match(line):
            fenced = not fenced
            lines.append(line)
            continue
        if fenced:
            lines.append(line)
            continue
        parts: list[str] = []
        position = 0
        for match in CODE_OR_LINK_TARGET.finditer(line):
            parts.append(convert(line[position : match.start()]))
            target = match.group(2)
            if target is None or URL_SCHEME.match(target):
                parts.append(match.group(0))
            else:
                path, hash_sign, fragment = target.partition("#")
                parts.append(f"]({path}{hash_sign}{convert(fragment)}")
            position = match.end()
        parts.append(convert(line[position:]))
        lines.append("".join(parts))
    return "".join(lines)


def interface_strings() -> dict[str, dict[str, str]]:
    """The interface strings of every locale; the converted ones are written beside their source.

    Raises ValueError when a language lacks a string that another one has.
    """
    strings: dict[str, dict[str, str]] = {}
    source = {locale.language: locale.strings for locale in LOCALES if locale.conversion is None}
    for locale in LOCALES:
        path = STRINGS / f"{locale.strings}.json"
        if locale.conversion is not None:
            convert = converter(locale.conversion)
            strings[locale.strings] = {key: convert(text) for key, text in strings[source[locale.language]].items()}
            path.write_text(json.dumps(strings[locale.strings], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        else:
            strings[locale.strings] = json.loads(path.read_text(encoding="utf-8"))
        if different := set(strings[locale.strings]) ^ set(strings[LOCALES[0].strings]):
            raise ValueError(f"interface strings not in every language: {', '.join(sorted(different))}")
    return strings


def stage(languages: dict[str, dict[str, Path]]) -> None:
    """Write the content of every locale and the sidebar."""
    strings = interface_strings()
    trees = {locale: pages_of(locale, languages) for locale in LOCALES}
    shutil.rmtree(CONTENT, ignore_errors=True)
    for locale, pages in trees.items():
        for name in pages:
            # `docs/users.md` beside `docs/users/` is published as the page of that directory.
            target = CONTENT / locale.path / f"{slug(name)}.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(published(name, pages, locale), encoding="utf-8")
        borrowed = sum(page.borrowed for page in pages.values())
        origin = f", converted with {locale.conversion}" if locale.conversion else ""
        print(f"staged {locale.strings}: {len(pages)} pages ({borrowed} filled from another language{origin})")
    SIDEBAR.write_text(json.dumps(sidebar(trees, strings), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


#: The kinds of `<link>` whose file the browser loads.
LOADED = {"stylesheet", "preload", "modulepreload", "icon"}


class Links(HTMLParser):
    """The anchors of one built page, the addresses its links lead to, and the files it loads.

    不看 `srcset`（网站里没有）和脚本里的地址（Head.astro 的中文字型、搜索索引，都由构建工具填入）。
    """

    def __init__(self, page: Path) -> None:
        super().__init__()
        self.anchors: set[str] = set()
        self.targets: set[str] = set()
        self.files: set[str] = set()
        self.feed(page.read_text(encoding="utf-8"))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if identifier := values.get("id"):
            self.anchors.add(identifier)
        if tag == "a" and (target := values.get("href")):
            self.targets.add(target)
        loaded = tag == "link" and LOADED.intersection((values.get("rel") or "").split())
        source = values.get("href") if loaded else values.get("src")
        # Astro writes the site's own files from the root; `//` starts the address of another host.
        if source and source.startswith("/") and not source.startswith("//"):
            self.files.add(unquote(urlsplit(source).path))


def dead_links(dist: Path) -> list[str]:
    """Links between the built pages that lead to no page or to an anchor the page does not have, and missing files."""

    def address(page: Path) -> str:
        path = f"/{page.relative_to(dist).as_posix().removesuffix('.html')}"
        return path.removesuffix("/index") or "/"

    pages = {address(path): Links(path) for path in sorted(dist.rglob("*.html"))}
    problems: list[str] = []
    for page, links in pages.items():
        problems += [f"{page}: no file at {file}" for file in sorted(links.files) if not (dist / file[1:]).is_file()]
        for target in sorted(links.targets):
            if URL_SCHEME.match(target) or target.startswith("//"):
                continue
            path, _, fragment = urljoin(page, unquote(target)).partition("#")
            path = path.removesuffix(".html").rstrip("/") or "/"
            if path not in pages:
                if not (dist / path[1:]).is_file():
                    problems.append(f"{page}: no page at {target}")
            elif fragment and fragment not in pages[path].anchors:
                problems.append(f"{page}: no such heading on the page: {unquote(target)}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("check", "stage", "verify"))
    arguments = parser.parse_args()

    if arguments.action == "verify":
        problems = dead_links(DIST)
        for problem in problems:
            print(problem)
        print(f"{len(problems)} links lead nowhere")
        return 1 if problems else 0

    languages = {language: source_files(language) for language in LANGUAGES}
    if not languages[FALLBACK_LANGUAGE]:
        print(f"error: {PUBLIC_DOCS / FALLBACK_LANGUAGE} has no Markdown files", file=sys.stderr)
        return 1

    problems = report(languages)
    for problem in problems:
        print(problem)
    counts = ", ".join(f"{language}={len(files)}" for language, files in sorted(languages.items()))
    print(f"source files: {counts}")

    if arguments.action == "check":
        return 1 if any(not p.startswith("note ") for p in problems) else 0

    try:
        stage(languages)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
