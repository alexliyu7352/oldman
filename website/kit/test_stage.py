"""stage.py: how a page of the docs becomes a page of a site, the menu, the report, and the link check.

Run with `python test_stage.py`. Only the tests of the conversion need more than the standard library: OpenCC.
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

import stage as stager

EN, ZH_HANS, ZH_HANT = "", "zh-Hans", "zh-Hant"
SETTINGS: dict[str, Any] = {
    "root": "..",
    "docs": "docs/public",
    "repository": "https://github.com/someone/project",
    "source": "zh",
    "languages": [
        {"path": EN, "tag": "en", "label": "English", "directory": "en", "width": 27},
        {"path": ZH_HANS, "tag": "zh-CN", "label": "简体中文", "directory": "zh", "width": 27},
        {"path": ZH_HANT, "tag": "zh-TW", "label": "繁體中文", "directory": "zh", "width": 27, "conversion": "s2twp"},
    ],
    "sections": {"users": "section.users", "api": "section.api"},
    "ownMenu": "api",
    "markBorrowed": False,
}
NOT_VERIFIED = "<!-- from: guide/content/en/guide/basics/app.md, Sanic 25.12.1; not verified -->\n"

_repository = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(_repository.cleanup)
HOME = Path(_repository.name).resolve() / "website"
HOME.mkdir()
(HOME / "site.json").write_text(json.dumps(SETTINGS), encoding="utf-8")
SITE = stager.load_site(HOME)
LOCALES = {locale.path: locale for locale in SITE.locales}
WIDTH = LOCALES[EN].width
#: A site with one language, no menu of its own and no names for its sections.
SMALL = replace(SITE, locales=SITE.locales[:1], source="en", sections={}, own_menu=None)


def pages(**texts: str) -> dict[str, stager.Page]:
    """English pages by file name, `__` standing for a directory."""
    names = {f"{key.replace('__', '/')}.md": text for key, text in texts.items()}
    return {name: stager.Page(SITE.docs / "en" / name, text, False) for name, text in names.items()}


def body(text: str, **others: str) -> str:
    """What the page `users/a.md` with this text looks like below its frontmatter."""
    return stager.published(SMALL, "users/a.md", pages(users__a=text, **others), SMALL.locales[0]).split("\n---\n\n", 1)[1]


class SettingsTest(unittest.TestCase):
    """site.json is read whole, and a setting that is missing is named."""

    def test_a_missing_setting_is_named(self) -> None:
        for name in ("docs", "ownMenu", "markBorrowed"):
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                settings = {key: value for key, value in SETTINGS.items() if key != name}
                (Path(directory) / "site.json").write_text(json.dumps(settings), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, f"site.json: no setting '{name}'"):
                    stager.load_site(Path(directory))


class ConvertMarkdownTest(unittest.TestCase):
    """What the Traditional Chinese staging converts, and what it must leave alone."""

    def setUp(self) -> None:
        convert = stager.converter("s2twp")
        self.convert = lambda text: stager.convert_markdown(text, convert)

    def test_prose_and_headings_use_taiwan_vocabulary(self) -> None:
        self.assertEqual("## 前臺命令\n\n普通函式在事件迴圈裡呼叫。\n", self.convert("## 前台命令\n\n普通函数在事件循环里调用。\n"))

    def test_words_the_dictionary_splits_wrongly_are_corrected(self) -> None:
        for source, expected in (
            ("这只影响显示，不是只隐藏", "這只影響顯示，不是只隱藏"),
            ("校验并发布一次，并发送信号", "校驗並發布一次，並發送訊號"),
            ("不要捕获并吞掉，并为连接配置", "不要捕獲並吞掉，並為連線配置"),
            ("它不合并并发请求，合并为一项", "它不合併併發請求，合併為一項"),
            ("并发出现时限制并发任务", "併發出現時限制併發任務"),
            ("合并列表，一并列出", "合併列表，一併列出"),
            ("合并并发布，更新集合并发送通知", "合併並發布，更新集合並發送通知"),
        ):
            with self.subTest(source):
                self.assertEqual(expected, self.convert(source))

    def test_code_blocks_and_code_spans_stay_as_written(self) -> None:
        page = '调用 `tui.ask("默认值")` 即可：\n\n```python\n# 默认配置\nname = "软件"\n```\n'
        self.assertEqual('呼叫 `tui.ask("默认值")` 即可：\n\n```python\n# 默认配置\nname = "软件"\n```\n', self.convert(page))

    def test_relative_anchors_follow_the_converted_headings(self) -> None:
        self.assertEqual(
            "見[前臺命令](background.md#前臺命令)和[本頁](#後臺任務)。", self.convert("见[前台命令](background.md#前台命令)和[本页](#后台任务)。")
        )

    def test_links_to_other_sites_stay_as_written(self) -> None:
        link = "[源码](https://github.com/alexliyu7352/oldman/blob/main/docs/public/zh/users/admin.md#找回密码)"
        self.assertEqual(link.replace("[源码]", "[原始碼]"), self.convert(link))


class PublishedPageTest(unittest.TestCase):
    """A repository page as the site gets it."""

    def pages(self, **texts: str) -> dict[str, stager.Page]:
        """Pages by file name, `__` standing for a directory and a leading `b_` for a page in another language."""
        pages = {}
        for key, text in texts.items():
            name = f"{key.removeprefix('b_').replace('__', '/')}.md"
            pages[name] = stager.Page(SITE.docs / ("en" if key.startswith("b_") else "zh") / name, text, key.startswith("b_"))
        return pages

    def test_the_heading_becomes_the_title_and_the_edit_link_names_the_source(self) -> None:
        page = stager.published(SITE, "users/a.md", self.pages(users__a='# `x` "a"\n\n第一段 [b](a.md)。\n\n## 二\n'), LOCALES[ZH_HANS])
        head, _, body = page.partition("\n---\n\n")
        self.assertIn('title: "x \\"a\\""', head)
        self.assertIn('description: "第一段 b。"', head)
        self.assertIn('editUrl: "https://github.com/someone/project/edit/main/docs/public/zh/users/a.md"', head)
        self.assertEqual("第一段 [b](/zh-Hans/docs/users/a)。\n\n## 二\n", body)

    def test_the_description_is_the_first_paragraph_of_text(self) -> None:
        for before in (
            "",
            "```python\nx = 1\n\ny = 2\n```\n\n",
            "~~~\na\n\nb\n~~~\n\n",
            "- a\n\n  ```css\n  a: b\n\n  c: d\n  ```\n\n",
            "> [!TIP]\n> a\n>\n> b\n\n",
            "| a |\n|---|\n\n",
            "![a](https://e.com/a.png)\n\n",
        ):
            with self.subTest(before):
                page = stager.published(
                    SITE,
                    "a.md",
                    self.pages(b="# b\n", a=f"# a\n\n{before}`x_.y` is its _own_,\n*first* [`list[*a]`](b.md) of `_one_`.\n\nMore.\n"),
                    LOCALES[EN],
                )
                self.assertIn('\ndescription: "x_.y is its own, first list[*a] of _one_."\n', page)

    def test_links_name_the_published_address_in_the_same_language(self) -> None:
        text = "# a\n\n[1](b.md#节) [2](../README.md) [3](README.md) [4](https://e.com/x.md) [5](#节) `[6](b.md)`\n\n```md\n[7](b.md)\n```\n"
        pages = self.pages(users__a=text, users__b="# b\n", users__README="# u\n", README="# r\n")
        for path, prefix in ((EN, ""), (ZH_HANT, "/zh-Hant")):
            body = stager.published(SITE, "users/a.md", pages, LOCALES[path]).split("\n---\n\n")[1]
            self.assertEqual(
                f"[1]({prefix}/docs/users/b#节) [2]({prefix}/docs) [3]({prefix}/docs/users) [4](https://e.com/x.md) [5](#节) `[6](b.md)`\n\n```md\n[7](b.md)\n```\n",
                body,
            )

    def test_an_anchor_is_dropped_when_the_other_page_is_in_another_language(self) -> None:
        pages = self.pages(a="# a\n\n[b](b.md#heading)\n", b_b="# b\n\n[a](a.md#节) [c](c.md#same)\n", b_c="# c\n")
        self.assertIn("[b](/docs/b)\n", stager.published(SITE, "a.md", pages, LOCALES[EN]))
        self.assertIn("[a](/docs/a) [c](/docs/c#same)\n", stager.published(SITE, "b.md", pages, LOCALES[EN]))

    def test_a_link_to_no_page_and_no_picture_stops_the_build(self) -> None:
        for target in ("gone.md", "../../images/gone.png", "../../LICENSE"):
            with self.subTest(target), self.assertRaisesRegex(ValueError, rf"docs/public/en/users/a\.md: no page for the link '{target}'"):
                body(f"# a\n\n[x]({target})\n")

    def test_a_picture_is_taken_from_the_staged_copy(self) -> None:
        picture = SITE.docs / "images" / "x.png"
        picture.parent.mkdir(parents=True)
        picture.touch()
        self.addCleanup(picture.unlink)
        self.assertEqual("![x](../../../../assets/docs/x.png)\n", body("# a\n\n![x](../../images/x.png)\n"))
        staged = SITE.content / "docs" / "users" / "a.md"
        self.assertEqual(SITE.images / "x.png", (staged.parent / "../../../../assets/docs/x.png").resolve())

    def test_only_a_page_that_says_so_is_not_verified(self) -> None:
        verified = NOT_VERIFIED.replace("not verified", "verified with project 0.2.0")
        for last, expected in ((NOT_VERIFIED, True), (NOT_VERIFIED.replace("\n", "  \n"), True), (verified, False), ("", False)):
            with self.subTest(last):
                page = stager.published(SMALL, "a.md", pages(a=f"# a\n\ntext\n\n{last}"), LOCALES[EN])
                self.assertEqual(expected, "\nunverified: true\n" in page.split("\n---\n")[0] + "\n")

    def test_a_state_that_is_neither_of_the_two_stops_the_build(self) -> None:
        for state in ("Not verified", "verified", "not verified yet"):
            with self.subTest(state), self.assertRaisesRegex(ValueError, r"basics/app\.md, Sanic 25\.12\.1"):
                body(f"# a\n\n{NOT_VERIFIED.replace('not verified', state)}")

    def test_a_borrowed_page_names_its_original_where_the_site_asks_for_it(self) -> None:
        borrowed = self.pages(b_users__a="# a\n")
        marking = replace(SITE, mark_borrowed=True)
        self.assertNotIn("original", stager.published(SITE, "users/a.md", borrowed, LOCALES[ZH_HANT]))
        self.assertIn('\noriginal: "/docs/users/a"\n', stager.published(marking, "users/a.md", borrowed, LOCALES[ZH_HANT]))
        self.assertNotIn("original", stager.published(marking, "users/a.md", self.pages(users__a="# a\n"), LOCALES[ZH_HANT]))
        # The original of a Chinese page is the Simplified one, not its conversion.
        chinese = {"users/a.md": stager.Page(SITE.docs / "zh" / "users/a.md", "# a\n", True)}
        self.assertIn('\noriginal: "/zh-Hans/docs/users/a"\n', stager.published(marking, "users/a.md", chinese, LOCALES[EN]))


class NoticeTest(unittest.TestCase):
    """GitHub's notices become Starlight's."""

    def test_each_kind_with_code_in_it(self) -> None:
        for kind, name in (("NOTE", "note"), ("IMPORTANT", "note"), ("TIP", "tip"), ("WARNING", "caution"), ("CAUTION", "danger")):
            with self.subTest(kind):
                text = f"before\n\n> [!{kind}]\n> one\n>\n> ```python\n> >>> 1\n>     2\n> ```\n\nafter"
                self.assertEqual(f"before\n\n:::{name}\none\n\n```python\n>>> 1\n    2\n```\n:::\n\nafter", stager.with_asides(text))

    def test_a_bold_first_line_is_the_title(self) -> None:
        self.assertEqual(":::note[New in 25.12]\n\ntext\n:::", stager.with_asides("> [!NOTE]\n> **New in 25.12**\n>\n> text"))
        self.assertEqual(":::note\n**Bold** and more\n:::", stager.with_asides("> [!NOTE]\n> **Bold** and more"))

    def test_quotations_and_code_stay_as_written(self) -> None:
        for text in ("> a quotation\n> [!NOTE]", "```md\n> [!NOTE]\n> text\n```"):
            with self.subTest(text):
                self.assertEqual(text, stager.with_asides(text))

    def test_a_kind_github_does_not_have_stops_the_build(self) -> None:
        with self.assertRaisesRegex(ValueError, r"docs/public/en/users/a.md: no notice is called \[!INFO\], only NOTE, "):
            body("# a\n\n> [!INFO]\n> text\n")

    def test_the_links_in_it_are_published_too(self) -> None:
        self.assertEqual(":::tip\n[b](/docs/users/a)\n:::\n", body("# a\n\n> [!TIP]\n> [b](a.md)\n"))


class SidebarTest(unittest.TestCase):
    """The order comes from each README, and nothing is lost."""

    def test_pages_follow_their_readme_and_the_api_reference_is_last(self) -> None:
        texts = {
            "README.md": "# r\n\n[u](users/README.md)\n",
            "users/README.md": "# u\n\n[b](b.md) [a](a.md#x) [other](../api/README.md)\n",
            "users/a.md": "# a\n",
            "users/b.md": "# b\n",
            "users/late.md": "# late\n",
            "api/README.md": "# api\n\n[m](oldman.web.md)\n",
            "api/oldman.web.md": "# m\n",
        }
        pages = {name: stager.Page(SITE.docs / "en" / name, text, False) for name, text in texts.items()}
        strings = {locale.strings: dict.fromkeys(["nav.overview", *SITE.sections.values()], locale.strings) for locale in SITE.locales}
        root, users, api = stager.sidebar(SITE, dict.fromkeys(SITE.locales, pages), strings)
        self.assertEqual({"slug": "docs"}, root)
        self.assertEqual(["docs/users", "docs/users/b", "docs/users/a", "docs/users/late"], [item["slug"] for item in users["items"]])
        self.assertEqual(["docs/api", "docs/api/oldman.web"], [item["slug"] for item in api["items"]])
        self.assertEqual({"zh-CN": "zh-Hans", "zh-TW": "zh-Hant"}, users["translations"])
        self.assertEqual([True, True], [users["collapsed"], api["collapsed"]])

    def sidebar(self, **readmes: str) -> tuple[list[dict[str, Any]], str]:
        """The pages of the group `users` when each language has the README given for it, and what was reported."""
        trees = {}
        for locale in SITE.locales:
            texts = {
                "README.md": "# r\n\n[u](users/README.md)\n",
                "users/README.md": readmes[locale.directory],
                "users/a.md": "# Long title of a\n",
                "users/b.md": "# Long title of b\n",
                # A module name cannot be shorter, so its length is never reported.
                "api/README.md": f"# api\n\n[{'m' * 2 * WIDTH}](m.md)\n",
                "api/m.md": "# m\n",
            }
            trees[locale] = {name: stager.Page(SITE.docs / locale.directory / name, text, False) for name, text in texts.items()}
        strings = {locale.strings: dict.fromkeys(["nav.overview", *SITE.sections.values()], "x") for locale in SITE.locales}
        with contextlib.redirect_stdout(io.StringIO()) as output:
            _, users, _ = stager.sidebar(SITE, trees, strings)
        return users["items"][1:], output.getvalue()

    def test_a_page_goes_by_the_words_of_its_first_link_in_each_language(self) -> None:
        items, reported = self.sidebar(en="# u\n\n[`A` short](a.md#x), [again](a.md)\n", zh="# u\n\n[乙](b.md) [甲](./a.md)\n")
        first = {"slug": "docs/users/a", "label": "A short", "translations": {"zh-CN": "甲", "zh-TW": "甲"}}
        self.assertEqual([first, {"slug": "docs/users/b", "label": "Long title of b", "translations": {"zh-CN": "乙", "zh-TW": "乙"}}], items)
        self.assertEqual("note     users/README.md does not list b; shown last\n", reported)

    def test_a_link_to_the_page_in_the_other_language_lists_it_too(self) -> None:
        github = f"{SITE.repository}/blob/main/docs/public"
        readme = f"# u\n\n[B (in Chinese)]({github}/zh/users/b.md) [A](a.md)\n"
        items, reported = self.sidebar(en=readme, zh=readme)
        self.assertEqual(["B (in Chinese)", "A"], [item["label"] for item in items])
        self.assertEqual("", reported)

    def test_links_to_other_places_are_not_entries_of_the_directory(self) -> None:
        elsewhere = ["../a.md", "../developers/a.md", "README.md", "https://e.com/users/a.md", f"{SITE.on_github}zh/developers/a.md"]
        readme = "".join(f"[no]({target}) " for target in elsewhere)
        self.assertEqual({"a": "A", "deep": "D"}, stager.readme_entries(SITE, "users", f"{readme}[A](a.md) [D](deep/b.md)"))

    def test_a_name_that_needs_a_second_line_is_reported(self) -> None:
        fits, long = "x" * WIDTH, "中" * (WIDTH // 2 + 1)
        _, reported = self.sidebar(en=f"[{fits}](a.md) [b](b.md)", zh=f"[{long}](a.md) [b](b.md)")
        self.assertEqual(f"note     users/a.md has a name too long for one line of the sidebar: {long}\n", reported)

    def test_a_site_without_a_menu_of_its_own_names_every_section_by_its_readme(self) -> None:
        tree = pages(README="# r\n\n[u](users/README.md)\n", users__README="# Users\n\n[A](a.md)\n", users__a="# a\n", api__README="# Reference\n")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            root, users, api = stager.sidebar(SMALL, {SMALL.locales[0]: tree}, {"en": {"nav.overview": "Overview"}})
        self.assertEqual(({"slug": "docs"}, "Users", "Reference"), (root, users["label"], api["label"]))
        self.assertEqual("note     README.md does not list api; shown last\n", output.getvalue())

    def test_a_directory_without_a_readme_stops_the_build(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "directory users has no README"):
            stager.sidebar(SMALL, {SMALL.locales[0]: pages(README="# r\n", users__a="# a\n")}, {"en": {"nav.overview": "Overview"}})

    def test_a_menu_without_a_readme_stops_the_build(self) -> None:
        for site, tree, missing in (
            (SMALL, pages(a="# a\n"), "README.md"),
            (replace(SMALL, own_menu="reference"), pages(README="# r\n"), "reference/README.md"),
        ):
            with self.subTest(missing), self.assertRaisesRegex(ValueError, f"no language has the page {missing}"):
                stager.sidebar(site, {site.locales[0]: tree}, {"en": {"nav.overview": "Overview"}})


class InterfaceStringsTest(unittest.TestCase):
    """The texts outside of the pages, of which a converted language has none of its own."""

    def strings(self, *paths: str) -> dict[str, dict[str, str]]:
        """Those of a site with these languages, the default one first."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        site = replace(SITE, home=Path(directory.name), locales=tuple(LOCALES[path] for path in paths))
        texts = site.home / "src" / "i18n"
        texts.mkdir(parents=True)
        (texts / "zh-Hans.json").write_text('{"a": "数据"}', encoding="utf-8")
        return stager.interface_strings(site)

    def test_a_converted_language_may_be_the_default_one(self) -> None:
        self.assertEqual({"zh-Hans": {"a": "数据"}, "zh-Hant": {"a": "資料"}}, self.strings(ZH_HANT, ZH_HANS))

    def test_a_conversion_of_nothing_is_an_error(self) -> None:
        with self.assertRaisesRegex(ValueError, "zh-TW is converted, but no other language has the directory 'zh'"):
            self.strings(ZH_HANT)


class ReportTest(unittest.TestCase):
    """Which translations no longer say what their source says."""

    def git(self, *arguments: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
        return subprocess.run(["git", *identity, *arguments], cwd=self.site.root, capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, name: str, text: str, day: int) -> str:
        """Write one file of the docs, commit it on that day and return the commit."""
        path = self.site.docs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.git("add", str(path))
        with mock.patch.dict("os.environ", {"GIT_COMMITTER_DATE": f"2026-01-{day:02}T00:00:00Z"}):
            self.git("commit", "-m", name)
        return self.git("rev-parse", "--short=8", "HEAD")

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        self.site = replace(SITE, home=root / "website", root=root, docs=root / "docs")
        self.git("init", "-q")

    def problems(self) -> list[str]:
        return stager.report(self.site, stager.source_files(self.site))

    def test_missing_and_extra_pages(self) -> None:
        self.commit("zh/a.md", "# a\n", 1)
        self.commit("en/b.md", "# b\n", 1)
        self.assertEqual(["missing  en/a.md", "note     en/b.md has no zh counterpart"], self.problems())

    def test_a_translation_that_names_its_commit_is_stale_when_the_source_changed_after_it(self) -> None:
        made_from = self.commit("zh/a.md", "# a\n", 1)
        self.commit("en/a.md", f"# a\n\n<!-- source: zh/a.md @ {made_from} -->\n", 2)
        self.assertEqual([], self.problems())
        self.commit("zh/a.md", "# a\n\nmore\n", 3)
        # Correcting a word in the translation does not bring it up to date.
        self.commit("en/a.md", f"# A\n\n<!-- source: zh/a.md @ {made_from} -->\n<!-- from: x; not verified -->\n", 4)
        self.assertEqual(["stale    en/a.md  (zh changed later)"], self.problems())

    def test_a_translation_of_a_file_that_does_not_exist_is_stale(self) -> None:
        made_from = self.commit("zh/a.md", "# a\n", 1)
        # Written without the language, and the name the file had before.
        for wrong in ("a.md", "zh/old.md"):
            with self.subTest(wrong):
                self.commit("en/a.md", f"# a\n\n<!-- source: {wrong} @ {made_from} -->\n", 2)
                self.assertEqual([f"stale    en/a.md  (its source {wrong} does not exist)"], self.problems())

    def test_a_line_shown_in_a_block_of_code_names_no_source(self) -> None:
        made_from = self.commit("zh/a.md", "# a\n", 1)
        example = "```html\n<!-- source: zh/b.md @ 0123abcd -->\n```\n"
        self.commit("en/a.md", f"# a\n\n{example}\n<!-- source: zh/a.md @ {made_from} -->\n", 2)
        self.assertEqual([], self.problems())

    def test_without_the_commit_the_later_change_decides(self) -> None:
        self.commit("zh/a.md", "# a\n", 1)
        # In a shallow clone every file changed in the one commit there is, at the same time.
        for day, last_line in ((1, ""), (5, "<!-- source: zh/a.md @ 0123abcd -->\n")):
            with self.subTest(last_line):
                self.commit("en/a.md", f"# a{last_line and ' b'}\n\n{last_line}", day)
                self.assertEqual([], self.problems())
        self.commit("zh/a.md", "# a\n\nmore\n", 6)
        self.assertEqual(["stale    en/a.md  (zh changed later)"], self.problems())


class DeadLinksTest(unittest.TestCase):
    """The check of the built site finds what a reader would run into."""

    def test_missing_pages_and_headings_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            dist = Path(directory)
            (dist / "docs").mkdir()
            (dist / "logo.svg").write_text("<svg/>")
            (dist / "a b.png").write_bytes(b"")
            links = ["/docs/b#y", "/docs/b.html", "/docs/b/", "/", "#x", "/logo.svg", "https://e.com/q", "/docs/c", "/docs/b#z", "b#%E8%8A%82"]
            anchors = "".join(f'<a href="{link}">l</a>' for link in links)
            files = (
                '<link rel="stylesheet" href="/gone.css"><link rel="shortcut icon" href="/gone.ico"><script src="/gone.js"></script>'
                '<link rel="canonical" href="/elsewhere"><img src="/logo.svg#i"><img src="/a%20b.png?v=1">'
                '<img src="https://e.com/p.png"><img src="//e.com/p.png"><img src="data:image/png;base64,AA=="><img src="../logo.svg"><img src="../../images/x.png">'
            )
            (dist / "docs/a.html").write_text(f'{files}<h1 id="x">a</h1>{anchors}', encoding="utf-8")
            (dist / "docs/b.html").write_text('<h2 id="y">b</h2><h2 id="节">c</h2>', encoding="utf-8")
            (dist / "index.html").write_text("<p>home</p>")
            self.assertEqual(
                [
                    "/docs/a: no file at /gone.css",
                    "/docs/a: no file at /gone.ico",
                    "/docs/a: no file at /gone.js",
                    "/docs/a: no file at /images/x.png",
                    "/docs/a: no such heading on the page: /docs/b#z",
                    "/docs/a: no page at /docs/c",
                ],
                stager.dead_links(dist),
            )


class ActionTest(unittest.TestCase):
    """What stops the build in the end: the exit status of each action."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve() / "website"
        english = {**SETTINGS, "source": "en", "languages": SETTINGS["languages"][:1], "sections": {}, "ownMenu": None}
        for name, text in (
            ("website/site.json", json.dumps(english)),
            ("website/src/i18n/en.json", '{"nav.overview": "Overview"}'),
            ("docs/public/en/README.md", "# r\n\n[a](a.md)\n"),
            ("docs/public/en/a.md", f"# a\n\n![x](../images/x.png)\n\n{NOT_VERIFIED}"),
            ("docs/public/images/x.png", ""),
        ):
            path = self.home.parent / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def run_action(self, action: str) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.chdir(self.home), mock.patch("sys.argv", ["stage.py", action]):
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                return stager.main(), output.getvalue()

    def test_stage_writes_the_pages_their_pictures_and_the_menu(self) -> None:
        status, output = self.run_action("stage")
        self.assertEqual(0, status, output)
        self.assertTrue(output.endswith("1 pages not verified yet\n"), output)
        source = self.home / "src"
        self.assertIn("(../../../assets/docs/x.png)", (source / "content/docs/docs/a.md").read_text(encoding="utf-8"))
        self.assertTrue((source / "assets/docs/x.png").is_file())
        self.assertEqual(["docs", "docs/a"], [entry["slug"] for entry in json.loads((source / "sidebar.json").read_text(encoding="utf-8"))])

    def test_check_lists_the_pages_nobody_has_checked_and_does_not_fail_for_them(self) -> None:
        status, output = self.run_action("check")
        self.assertEqual((0, "source files: en=2\nnot verified  en/a.md\n1 pages not verified\n"), (status, output))

    def test_a_page_that_cannot_be_read_as_meant_is_a_failure(self) -> None:
        page = self.home.parent / "docs/public/en/a.md"
        for text, actions in (
            (f"# a\n\n{NOT_VERIFIED.replace('not verified', 'verified')}", ("check", "stage")),
            ("# a\n\n[x](gone.md)\n", ("stage",)),
        ):
            page.write_text(text, encoding="utf-8")
            for action in actions:
                with self.subTest(text, action=action):
                    status, output = self.run_action(action)
                    self.assertEqual(1, status)
                    self.assertIn("error: ", output)

    def test_a_dead_link_is_a_failure(self) -> None:
        dist = self.home / "dist"
        dist.mkdir()
        (dist / "index.html").write_text('<a href="/">home</a>', encoding="utf-8")
        self.assertEqual((0, "0 links lead nowhere\n"), self.run_action("verify"))
        (dist / "index.html").write_text('<a href="/gone">gone</a>', encoding="utf-8")
        self.assertEqual((1, "/: no page at /gone\n1 links lead nowhere\n"), self.run_action("verify"))


if __name__ == "__main__":
    unittest.main()
