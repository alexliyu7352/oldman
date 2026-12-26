#!/usr/bin/env python3
"""Assemble the content of a documentation site from Markdown that reads well on GitHub, and check the built site.

A repository keeps one directory per language, `<docs>/<language>/`. Starlight wants something
else: one content tree with a directory per locale, a title in each page's frontmatter, notices
of its own kind, and links that name the published address. This script is the adapter, so
neither the repository layout nor the pages follow Starlight. The settings are in `site.json`
of the site, which the Astro side reads as well; README.md beside this file explains them.

Every locale's tree is **complete**: its own file when it exists, another language's file when
it does not. No link can lead to a page that one language lacks.

A locale with a `conversion` has no directory of its own: it is another locale's pages and
interface strings run through OpenCC. Nothing of it is committed, so it cannot fall behind.

Usage, in the directory of the site:
    stage.py check     report gaps, stale translations and pages not verified yet; exit 1 for the first two
    stage.py stage     assemble the site's content, reporting gaps without failing
    stage.py verify    look for links and anchors in dist/ that lead nowhere
"""

from __future__ import annotations

import argparse
import json
import os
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


@dataclass(frozen=True)
class Locale:
    """One language of the site: where its pages come from and where they are published."""

    #: Directory of the locale's pages and first part of their address; empty for the default language.
    path: str
    #: Language tag of the pages; Starlight has its own interface strings under these tags.
    tag: str
    #: Directory below the docs that its pages are written in.
    directory: str
    #: The longest name that stays on one line of the sidebar; a Chinese character counts as two.
    width: int
    #: OpenCC configuration when the locale is converted. s2twp converts characters and
    #: phrases to Taiwan usage: 函数 -> 函式, 数据 -> 資料, 线程 -> 執行緒.
    conversion: str | None = None

    @property
    def strings(self) -> str:
        """Name of its interface strings in src/i18n."""
        return self.path or self.tag


@dataclass(frozen=True)
class Site:
    """What `site.json` says, as far as this script needs it."""

    #: Directory of the site itself, with `site.json` in it.
    home: Path
    #: Root of the repository, and the directory in it that has one directory per language.
    root: Path
    docs: Path
    repository: str
    #: The languages of the site, the default one first.
    locales: tuple[Locale, ...]
    #: Directory of the language the pages are written in: a page another one lacks is shown in this one.
    source: str
    #: Directories whose sidebar name is an interface string; any other uses the title of its README.
    sections: dict[str, str]
    #: The directory with a sidebar to itself (route-data.ts), so the README above it need not list it.
    own_menu: str | None
    #: Whether a page shown in another language says so and names the original to search engines.
    mark_borrowed: bool

    @property
    def content(self) -> Path:
        return self.home / "src" / "content" / "docs"

    @property
    def images(self) -> Path:
        """The staged copy of `<docs>/images`, which the pages of every language share."""
        return self.home / "src" / "assets" / "docs"

    @property
    def on_github(self) -> str:
        """Where GitHub shows the docs; the language comes next."""
        return f"{self.repository}/blob/main/{self.docs.relative_to(self.root)}/"


def load_site(home: Path) -> Site:
    """Read `site.json`. Raises ValueError when a setting is missing."""
    settings = json.loads((home / "site.json").read_text(encoding="utf-8"))
    try:
        root = (home / settings["root"]).resolve()
        return Site(
            home=home,
            root=root,
            docs=root / settings["docs"],
            repository=settings["repository"],
            locales=tuple(
                Locale(entry["path"], entry["tag"], entry["directory"], entry["width"], entry.get("conversion")) for entry in settings["languages"]
            ),
            source=settings["source"],
            sections=settings["sections"],
            own_menu=settings["ownMenu"],
            mark_borrowed=settings["markBorrowed"],
        )
    except KeyError as error:
        raise ValueError(f"site.json: no setting {error}") from error


#: Every page is published below this path; the home page is the site's own.
DOCS = "docs"

FENCE = re.compile(r"^\s*(```|~~~)")
#: A code span, or the target of a Markdown link (`](target`).
CODE_OR_LINK_TARGET = re.compile(r"(`+).+?\1|\]\(([^)\s]+)")
URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
#: A link to a Markdown file: its words, and its target without the anchor.
LINK = re.compile(r"\[([^\]]+)\]\(([^)\s#]+\.md)[^)]*\)")
#: Words OpenCC's phrase tables split in the wrong place, as they come out of the conversion.
#: 这些页面从不用量词“隻”；“并”是“并且”时写“並”，只有“并发”“合并”“一并”才是“併”。
#: 所以“合併列表”“一併列出”保持原样，而“集合并发送”里的“合并”不是一个词。
CORRECTIONS = {
    "s2twp": (
        (re.compile("隻"), "只"),
        (re.compile("(?<!一)(?<!(?<!集)合)併(?=發[布送]|發出(?![現錯])|吞掉|列)|(?<=，)併(?=為)"), "並"),
        (re.compile("合並(?=併)"), "合併"),
    ),
}
TITLE = re.compile(r"^#\s+(.+)$")
#: The first line of a notice as GitHub writes it, and Starlight's name for each kind.
NOTICE = re.compile(r"^( *)> \[!([A-Z]+)\]\s*$")
ASIDES = {"NOTE": "note", "IMPORTANT": "note", "TIP": "tip", "WARNING": "caution", "CAUTION": "danger"}
#: The line of a page that came from another project: where from, and whether it has been checked.
#: `not verified` 会在页面顶部加一条说明；没有这一行的页面不受影响。
ORIGIN = "<!-- from:"
STATE = re.compile(rf"{ORIGIN} .+; (not verified|verified with .+) -->")
#: The line of a translated page: the file it was made from, below the docs, and the commit it had then.
TRANSLATED = re.compile(r"^<!-- source: (\S+) @ ([0-9a-f]{7,40}) -->\s*$", re.MULTILINE)
#: What a page's description leaves out: the marks of code, links and emphasis. The second group is what is in a code span.
MARKUP = re.compile(r"(`+)(.+?)\1|\]\([^)]*\)|[\[*]|(?<!\w)_(?=[^\W_])|(?<=[^\W_])_(?!\w)", re.DOTALL)
#: A block of code or a notice, from its first line to its last.
BLOCK = re.compile(r"^ *(```|~~~|:::).*\n(?:.*\n)*? *\1 *$", re.MULTILINE)


def source_files(site: Site) -> dict[str, dict[str, Path]]:
    """Every Markdown file by language, keyed by its path relative to that language."""
    languages = dict.fromkeys([*(locale.directory for locale in site.locales), site.source])
    return {
        language: {str(path.relative_to(site.docs / language)): path for path in sorted((site.docs / language).rglob("*.md"))}
        for language in languages
    }


def git_log(site: Site, *arguments: str) -> str | None:
    """What `git log` prints, or None when it fails, as it does for a commit this clone does not have."""
    result = subprocess.run(["git", "log", *arguments], cwd=site.root, capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def stale(site: Site, source: Path, translation: Path) -> str:
    """Why the translation may no longer say what its source says; empty when it does.

    译文写了 `<!-- source: … @ 提交 -->` 就看那次提交之后原文有没有改过：之后只改译文错字，不会让它看起来是新的。
    没写，或者这份克隆里没有那次提交（CI 的浅克隆），就比较两个文件最后一次提交的时间。
    """
    later = f"{site.source} changed later"
    # A page about translating may show such a line in a block of code.
    if match := TRANSLATED.search(BLOCK.sub("", translation.read_text(encoding="utf-8"))):
        # `git log` prints nothing for a file that never existed, as for one that did not change.
        if not (named := site.docs / match.group(1)).is_file():
            return f"its source {match.group(1)} does not exist"
        changes = git_log(site, "-1", "--format=%h", f"{match.group(2)}..HEAD", "--", str(named))
        if changes is not None:
            return later if changes else ""
    source_time, translation_time = (int(git_log(site, "-1", "--format=%ct", "--", str(path)) or 0) for path in (source, translation))
    return later if source_time > translation_time else ""


def report(site: Site, languages: dict[str, dict[str, Path]]) -> list[str]:
    """Describe what a reader of the languages that the pages are not written in would not get.

    Two different gaps, and they fail differently: a missing translation is visible
    (the page shows the other language), a stale one is not (it reads as current).
    """
    problems: list[str] = []
    source = languages[site.source]

    for language, files in languages.items():
        if language == site.source:
            continue
        for name in sorted(set(source) - set(files)):
            problems.append(f"missing  {language}/{name}")
        for name in sorted(set(source) & set(files)):
            if reason := stale(site, source[name], files[name]):
                problems.append(f"stale    {language}/{name}  ({reason})")

    extra = sorted(set().union(*(set(files) for files in languages.values())) - set(source))
    for name in extra:
        owner = next(language for language, files in languages.items() if name in files)
        problems.append(f"note     {owner}/{name} has no {site.source} counterpart")

    return problems


@dataclass(frozen=True)
class Page:
    """One page of a locale, still written as in the repository."""

    source: Path
    text: str
    #: The text is in another language, because this one has no such page yet.
    borrowed: bool


def pages_of(site: Site, locale: Locale, languages: dict[str, dict[str, Path]]) -> dict[str, Page]:
    """The complete tree of one locale, gaps filled from the other languages."""
    convert = converter(locale.conversion) if locale.conversion else None
    # Prefer the authoring language, then anything that has the page at all.
    order = [locale.directory, site.source, *languages]
    pages: dict[str, Page] = {}
    for name in sorted(set().union(*(set(files) for files in languages.values()))):
        language = next(language for language in order if name in languages[language])
        source = languages[language][name]
        text = source.read_text(encoding="utf-8")
        borrowed = language != locale.directory
        # A page in another language has nothing to convert.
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


def not_verified(text: str) -> bool:
    """Whether the page says of itself that nobody has checked it against this project.

    Raises ValueError when its line about the origin says neither that nor what it was checked with.
    """
    for line in text.splitlines():
        if (line := line.strip()).startswith(ORIGIN):
            if (state := STATE.fullmatch(line)) is None:
                raise ValueError(f"neither `; not verified -->` nor `; verified with ... -->` at the end of the line: {line}")
            return state.group(1) == "not verified"
    return False


def with_asides(text: str) -> str:
    """GitHub's notices as Starlight's. A first line that is all bold becomes the title of the notice.

    Raises ValueError for a kind GitHub does not have.
    """
    out: list[str] = []
    lines = text.split("\n")
    fenced = False
    while lines:
        line = lines.pop(0)
        if FENCE.match(line):
            fenced = not fenced
        # Only the first line of a quotation makes a notice of it.
        quoted = bool(out) and out[-1].lstrip().startswith(">")
        notice = None if fenced or quoted else NOTICE.match(line)
        if notice is None:
            out.append(line)
            continue
        indent, kind = notice.groups()
        if kind not in ASIDES:
            raise ValueError(f"no notice is called [!{kind}], only {', '.join(ASIDES)}")
        body: list[str] = []
        while lines and lines[0].startswith(f"{indent}>"):
            body.append(lines.pop(0).removeprefix(f"{indent}>").removeprefix(" "))
        title = re.fullmatch(r"\*\*([^*]+)\*\*", body[0]) if body else None
        label = f"[{title.group(1)}]" if title else ""
        content = body[1:] if title else body
        out += [f"{indent}{part}".rstrip() for part in (f":::{ASIDES[kind]}{label}", *content, ":::")]
    return "\n".join(out)


def description_of(text: str) -> str:
    """The first paragraph of the page itself, not of its code or its notices, for search engines; it may begin with a code span."""
    for block in BLOCK.sub("", text).split("\n\n"):
        if re.match(r"[^\s#>|<:!-]", block := block.strip()):
            plain = " ".join(MARKUP.sub(lambda match: match.group(2) or "", block).split())
            return plain if len(plain) <= 160 else f"{plain[:159].rstrip()}…"
    return ""


def original_address(site: Site, name: str, page: Page) -> str:
    """The published address of a borrowed page in the language it is written in."""
    directory = page.source.relative_to(site.docs).parts[0]
    owner = next(locale for locale in site.locales if locale.directory == directory and locale.conversion is None)
    return f"/{join(owner.path, slug(name))}"


def published(site: Site, name: str, pages: dict[str, Page], locale: Locale) -> str:
    """One page as Starlight reads it: frontmatter, no title of its own, links to published addresses.

    Raises ValueError for a relative link that leads to no page and no picture, and for an unknown notice.
    """
    page = pages[name]
    try:
        text = with_asides(page.text)
    except ValueError as error:
        raise ValueError(f"{page.source.relative_to(site.root)}: {error}") from error
    staged_in = (site.content / locale.path / slug(name)).parent

    def address(match: re.Match[str]) -> str:
        target = match.group(2)
        if target is None or target.startswith("#") or URL_SCHEME.match(target):
            return match.group(0)
        path, _, fragment = target.partition("#")
        picture = (page.source.parent / path).resolve()
        if picture.parent == site.docs / "images" and picture.is_file():
            return f"]({os.path.relpath(site.images / picture.name, staged_in)}"
        linked = normpath(join(dirname(name), path))
        if linked not in pages:
            raise ValueError(f"{page.source.relative_to(site.root)}: no page for the link {target!r}")
        # The headings of a page in another language are others, so their anchors do not exist.
        if fragment and page.borrowed == pages[linked].borrowed:
            return f"](/{join(locale.path, slug(linked))}#{fragment}"
        return f"](/{join(locale.path, slug(linked))}"

    lines: list[str] = []
    fenced = titled = False
    for line in text.splitlines(keepends=True):
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced and not titled and TITLE.match(line):
            titled = True
            continue
        lines.append(line if fenced else CODE_OR_LINK_TARGET.sub(address, line))
    body = "".join(lines).lstrip("\n")

    fields: dict[str, Any] = {
        "title": title_of(page),
        "description": description_of(body),
        # The staged copy is not in the repository, so the link names the file it was made from.
        "editUrl": f"{site.repository}/edit/main/{page.source.relative_to(site.root)}",
        "unverified": not_verified(page.text),
        "original": original_address(site, name, page) if site.mark_borrowed and page.borrowed else None,
    }
    # A JSON value is a valid YAML value.
    head = "".join(f"{key}: {json.dumps(value, ensure_ascii=False)}\n" for key, value in fields.items() if value)
    return f"---\n{head}---\n\n{body}"


def readme_entries(site: Site, directory: str, text: str) -> dict[str, str]:
    """What a README lists of its own directory, in that order, with the words of the first link to each.

    文件按文件名列，子目录只列一次；指向别的目录的链接是正文里的参考，不算。
    只有另一种语言的页面，README 用它在 GitHub 上的地址链接，它也属于这个目录。
    """
    prefix = f"{directory}/" if directory else ""
    entries: dict[str, str] = {}
    for words, target in LINK.findall(text):
        if target.startswith(site.on_github):
            path = target.removeprefix(site.on_github).partition("/")[2]
        elif URL_SCHEME.match(target):
            continue
        else:
            path = normpath(join(directory, target))
        entry = path.removeprefix(prefix).removesuffix(".md").split("/")[0]
        if path.startswith(prefix) and entry not in ("..", "README"):
            entries.setdefault(entry, words.replace("`", ""))
    return entries


def columns(words: str) -> int:
    """How wide a name is: a Chinese character is as wide as two letters."""
    return sum(2 if unicodedata.east_asian_width(character) in "WF" else 1 for character in words)


def sidebar(site: Site, trees: dict[Locale, dict[str, Page]], strings: dict[str, dict[str, str]]) -> list[dict[str, Any]]:
    """The sidebar in Starlight's form: one group per directory, in the order its README lists the pages.

    The README is where a reader is told what to read first, so the order is written there
    and nowhere else, and so are the names: a page goes by the words of its link, which are
    shorter than its title. A page the README does not mention comes last, by its title, with a warning.
    Every group starts closed; Starlight opens the one that holds the current page.
    """
    default = site.locales[0]
    names = sorted(trees[default])
    for directory in ("", site.own_menu):
        if directory is not None and join(directory, "README.md") not in names:
            raise ValueError(f"no language has the page {join(directory, 'README.md')}, which gives the order and the names of a menu")

    def labelled(label: Callable[[Locale], str]) -> dict[str, Any]:
        others = {locale.tag: label(locale) for locale in site.locales if locale is not default}
        return {"label": label(default), "translations": others}

    def items(directory: str) -> list[dict[str, Any]]:
        prefix = f"{directory}/" if directory else ""
        present = list(dict.fromkeys(name[len(prefix) :].removesuffix(".md").split("/")[0] for name in names if name.startswith(prefix)))
        present = [entry for entry in present if entry != "README" and f"{prefix}{entry}" != site.own_menu]
        links = {locale: readme_entries(site, directory, trees[locale][f"{prefix}README.md"].text) for locale in site.locales}
        listed = [entry for entry in links[default] if entry in present]
        unlisted = [entry for entry in present if entry not in listed]
        if unlisted:
            print(f"note     {prefix}README.md does not list {', '.join(unlisted)}; shown last")

        def page(entry: str) -> dict[str, Any]:
            name = f"{prefix}{entry}.md"
            if name not in names:
                raise ValueError(f"the directory {prefix}{entry} has no README.md, which gives the order and the names of its menu")
            words = {locale: links[locale].get(entry) or title_of(trees[locale][name]) for locale in site.locales}
            label = labelled(words.__getitem__)
            # The menu of its own is for a reference: its pages go by names from the code, which cannot be shorter.
            too_long = [words[locale] for locale in site.locales if columns(words[locale]) > locale.width] if directory != site.own_menu else []
            for name_shown in dict.fromkeys(too_long):
                print(f"note     {name} has a name too long for one line of the sidebar: {name_shown}")
            return {"slug": slug(name), **label}

        return [group(f"{prefix}{entry}") if f"{prefix}{entry}/README.md" in names else page(entry) for entry in [*listed, *unlisted]]

    def group(directory: str) -> dict[str, Any]:
        key = site.sections.get(directory)
        readme = f"{directory}/README.md"
        label = labelled(lambda locale: strings[locale.strings][key] if key else title_of(trees[locale][readme]))
        overview = {"slug": slug(readme), **labelled(lambda locale: strings[locale.strings]["nav.overview"])}
        return {**label, "collapsed": True, "items": [overview, *items(directory)]}

    return [{"slug": DOCS}, *items(""), *([group(site.own_menu)] if site.own_menu else [])]


def converter(configuration: str) -> Callable[[str], str]:
    """OpenCC's converter for one configuration, with our corrections. Imported here: only staging needs it."""
    import opencc

    convert = opencc.OpenCC(configuration).convert
    corrections = CORRECTIONS.get(configuration, ())

    def corrected(text: str) -> str:
        text = convert(text)
        for wrong, right in corrections:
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


def interface_strings(site: Site) -> dict[str, dict[str, str]]:
    """The interface strings of every locale; the converted ones are written beside their source.

    Raises ValueError when a language lacks a string that another one has, and for a conversion of nothing.
    """
    strings: dict[str, dict[str, str]] = {}
    source: dict[str, str] = {}
    # The converted ones last: any language may be the default one, which is the first in the settings.
    for locale in sorted(site.locales, key=lambda locale: locale.conversion is not None):
        path = site.home / "src" / "i18n" / f"{locale.strings}.json"
        if locale.conversion is None:
            source[locale.directory] = locale.strings
            strings[locale.strings] = json.loads(path.read_text(encoding="utf-8"))
        elif locale.directory not in source:
            raise ValueError(f"site.json: {locale.tag} is converted, but no other language has the directory {locale.directory!r}")
        else:
            convert = converter(locale.conversion)
            strings[locale.strings] = {key: convert(text) for key, text in strings[source[locale.directory]].items()}
            path.write_text(json.dumps(strings[locale.strings], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for locale in site.locales:
        if different := set(strings[locale.strings]) ^ set(strings[site.locales[0].strings]):
            raise ValueError(f"interface strings not in every language: {', '.join(sorted(different))}")
    return strings


def stage(site: Site, languages: dict[str, dict[str, Path]]) -> None:
    """Write the content of every locale and the sidebar."""
    strings = interface_strings(site)
    trees = {locale: pages_of(site, locale, languages) for locale in site.locales}
    shutil.rmtree(site.content, ignore_errors=True)
    shutil.rmtree(site.images, ignore_errors=True)
    if (site.docs / "images").is_dir():
        shutil.copytree(site.docs / "images", site.images)
    for locale, pages in trees.items():
        for name in pages:
            # `docs/users.md` beside `docs/users/` is published as the page of that directory.
            target = site.content / locale.path / f"{slug(name)}.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(published(site, name, pages, locale), encoding="utf-8")
        borrowed = sum(page.borrowed for page in pages.values())
        origin = f", converted with {locale.conversion}" if locale.conversion else ""
        print(f"staged {locale.strings}: {len(pages)} pages ({borrowed} filled from another language{origin})")
    menu = site.home / "src" / "sidebar.json"
    menu.write_text(json.dumps(sidebar(site, trees, strings), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


#: The kinds of `<link>` whose file the browser loads.
LOADED = {"stylesheet", "preload", "modulepreload", "icon"}


class Links(HTMLParser):
    """The anchors of one built page, the addresses its links lead to, and the files it loads.

    不看 `srcset` 和脚本里的地址（Head.astro 的字型、搜索索引）：两者都由构建工具填入。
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
        # `//` starts the address of another host.
        if source and not URL_SCHEME.match(source) and not source.startswith("//"):
            self.files.add(unquote(urlsplit(source).path))


def dead_links(dist: Path) -> list[str]:
    """Links between the built pages that lead to no page or to an anchor the page does not have, and missing files."""

    def address(page: Path) -> str:
        path = f"/{page.relative_to(dist).as_posix().removesuffix('.html')}"
        return path.removesuffix("/index") or "/"

    pages = {address(path): Links(path) for path in sorted(dist.rglob("*.html"))}
    problems: list[str] = []
    for page, links in pages.items():
        # A browser ignores `..` above the root.
        files = sorted({f"/{urljoin(page, file).lstrip('/')}" for file in links.files})
        problems += [f"{page}: no file at {file}" for file in files if not (dist / file[1:]).is_file()]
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

    home = Path.cwd()

    if arguments.action == "verify":
        problems = dead_links(home / "dist")
        for problem in problems:
            print(problem)
        print(f"{len(problems)} links lead nowhere")
        return 1 if problems else 0

    try:
        site = load_site(home)
        languages = source_files(site)
        if not languages[site.source]:
            raise ValueError(f"{site.docs / site.source} has no Markdown files")
        problems = report(site, languages)
        for problem in problems:
            print(problem)
        print(f"source files: {', '.join(f'{language}={len(files)}' for language, files in sorted(languages.items()))}")
        waiting = [
            f"{language}/{name}"
            for language, files in languages.items()
            for name, path in files.items()
            if not_verified(path.read_text(encoding="utf-8"))
        ]
        if arguments.action == "check":
            for name in waiting:
                print(f"not verified  {name}")
            print(f"{len(waiting)} pages not verified")
            return 1 if any(not problem.startswith("note ") for problem in problems) else 0
        stage(site, languages)
        if waiting:
            print(f"{len(waiting)} pages not verified yet")
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
