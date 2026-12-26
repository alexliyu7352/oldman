"""The docs-site script: Traditional Chinese conversion, page assembly and the link check."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "build-docs-site.py"
EN, ZH_HANS, ZH_HANT = "", "zh-Hans", "zh-Hant"


def _load_stager() -> ModuleType:
    spec = importlib.util.spec_from_file_location("build_docs_site", SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError("Cannot load the docs-site staging script")
    module = importlib.util.module_from_spec(spec)
    # A dataclass looks its own module up while it is being defined.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


stager = _load_stager()
LOCALES = {locale.path: locale for locale in stager.LOCALES}


class ConvertMarkdownTest(unittest.TestCase):
    """What the Traditional Chinese staging converts, and what it must leave alone."""

    def setUp(self) -> None:
        convert = stager.converter(LOCALES[ZH_HANT].conversion)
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

    def pages(self, **texts: str) -> dict[str, object]:
        """Pages by file name, `__` standing for a directory and a leading `b_` for a page in another language."""
        pages = {}
        for key, text in texts.items():
            name = f"{key.removeprefix('b_').replace('__', '/')}.md"
            pages[name] = stager.Page(stager.PUBLIC_DOCS / "zh" / name, text, key.startswith("b_"))
        return pages

    def test_the_heading_becomes_the_title_and_the_edit_link_names_the_source(self) -> None:
        page = stager.published("users/a.md", self.pages(users__a='# `x` "a"\n\n第一段 [b](a.md)。\n\n## 二\n'), LOCALES[ZH_HANS])
        head, _, body = page.partition("\n---\n\n")
        self.assertIn('title: "x \\"a\\""', head)
        self.assertIn('description: "第一段 b。"', head)
        self.assertIn('editUrl: "https://github.com/alexliyu7352/oldman/edit/main/docs/public/zh/users/a.md"', head)
        self.assertEqual("第一段 [b](/zh-Hans/docs/users/a)。\n\n## 二\n", body)

    def test_the_description_is_the_first_paragraph_and_never_code(self) -> None:
        for before in ("", "```python\nx = 1\n\ny = 2\n```\n\n", "~~~\na\n\nb\n~~~\n\n", "- a\n\n  ```css\n  a: b\n\n  c: d\n  ```\n\n"):
            with self.subTest(before):
                page = stager.published("a.md", self.pages(a=f"# a\n\n{before}`x.y` is\n*first*.\n\nMore.\n"), LOCALES[EN])
                self.assertIn('\ndescription: "x.y is first."\n', page)

    def test_links_name_the_published_address_in_the_same_language(self) -> None:
        text = "# a\n\n[1](b.md#节) [2](../README.md) [3](README.md) [4](https://e.com/x.md) [5](#节) `[6](b.md)`\n\n```md\n[7](b.md)\n```\n"
        pages = self.pages(users__a=text, users__b="# b\n", users__README="# u\n", README="# r\n")
        for path, prefix in ((EN, ""), (ZH_HANT, "/zh-Hant")):
            body = stager.published("users/a.md", pages, LOCALES[path]).split("\n---\n\n")[1]
            self.assertEqual(
                f"[1]({prefix}/docs/users/b#节) [2]({prefix}/docs) [3]({prefix}/docs/users) [4](https://e.com/x.md) [5](#节) `[6](b.md)`\n\n```md\n[7](b.md)\n```\n",
                body,
            )

    def test_an_anchor_is_dropped_when_the_other_page_is_in_another_language(self) -> None:
        pages = self.pages(a="# a\n\n[b](b.md#heading)\n", b_b="# b\n\n[a](a.md#节) [c](c.md#same)\n", b_c="# c\n")
        self.assertIn("[b](/docs/b)\n", stager.published("a.md", pages, LOCALES[EN]))
        self.assertIn("[a](/docs/a) [c](/docs/c#same)\n", stager.published("b.md", pages, LOCALES[EN]))

    def test_a_link_to_no_page_stops_the_build(self) -> None:
        with self.assertRaisesRegex(ValueError, r"docs/public/zh/a\.md: no page for the link 'gone\.md'"):
            stager.published("a.md", self.pages(a="# a\n\n[x](gone.md)\n"), LOCALES[EN])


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
        pages = {name: stager.Page(stager.PUBLIC_DOCS / "en" / name, text, False) for name, text in texts.items()}
        strings = {locale.strings: dict.fromkeys(["nav.overview", *stager.SECTION_LABELS.values()], locale.strings) for locale in stager.LOCALES}
        root, users, api = stager.sidebar(dict.fromkeys(stager.LOCALES, pages), strings)
        self.assertEqual({"slug": "docs"}, root)
        self.assertEqual(["docs/users", "docs/users/b", "docs/users/a", "docs/users/late"], [item["slug"] for item in users["items"]])
        self.assertEqual(["docs/api", "docs/api/oldman.web"], [item["slug"] for item in api["items"]])
        self.assertEqual({"zh-CN": "zh-Hans", "zh-TW": "zh-Hant"}, users["translations"])
        self.assertEqual([True, True], [users["collapsed"], api["collapsed"]])

    def sidebar(self, **readmes: str) -> tuple[list[dict[str, Any]], str]:
        """The pages of the group `users` when each language has the README given for it, and what was reported."""
        trees = {}
        for locale in stager.LOCALES:
            texts = {
                "README.md": "# r\n\n[u](users/README.md)\n",
                "users/README.md": readmes[locale.language],
                "users/a.md": "# Long title of a\n",
                "users/b.md": "# Long title of b\n",
                # A module name cannot be shorter, so its length is never reported.
                "api/README.md": f"# api\n\n[{'m' * 2 * stager.NAME_WIDTH}](m.md)\n",
                "api/m.md": "# m\n",
            }
            trees[locale] = {name: stager.Page(stager.PUBLIC_DOCS / locale.language / name, text, False) for name, text in texts.items()}
        strings = {locale.strings: dict.fromkeys(["nav.overview", *stager.SECTION_LABELS.values()], "x") for locale in stager.LOCALES}
        with contextlib.redirect_stdout(io.StringIO()) as output:
            _, users, _ = stager.sidebar(trees, strings)
        return users["items"][1:], output.getvalue()

    def test_a_page_goes_by_the_words_of_its_first_link_in_each_language(self) -> None:
        items, reported = self.sidebar(en="# u\n\n[`A` short](a.md#x), [again](a.md)\n", zh="# u\n\n[乙](b.md) [甲](./a.md)\n")
        first = {"slug": "docs/users/a", "label": "A short", "translations": {"zh-CN": "甲", "zh-TW": "甲"}}
        self.assertEqual([first, {"slug": "docs/users/b", "label": "Long title of b", "translations": {"zh-CN": "乙", "zh-TW": "乙"}}], items)
        self.assertEqual("note     users/README.md does not list b; shown last\n", reported)

    def test_a_link_to_the_page_in_the_other_language_lists_it_too(self) -> None:
        github = f"{stager.REPOSITORY}/blob/main/docs/public"
        readme = f"# u\n\n[B (in Chinese)]({github}/zh/users/b.md) [A](a.md)\n"
        items, reported = self.sidebar(en=readme, zh=readme)
        self.assertEqual(["B (in Chinese)", "A"], [item["label"] for item in items])
        self.assertEqual("", reported)

    def test_links_to_other_places_are_not_entries_of_the_directory(self) -> None:
        elsewhere = ["../a.md", "../developers/a.md", "README.md", "https://e.com/users/a.md", f"{stager.ON_GITHUB}zh/developers/a.md"]
        readme = "".join(f"[no]({target}) " for target in elsewhere)
        self.assertEqual({"a": "A", "deep": "D"}, stager.readme_entries("users", f"{readme}[A](a.md) [D](deep/b.md)"))

    def test_a_name_that_needs_a_second_line_is_reported(self) -> None:
        fits, long = "x" * stager.NAME_WIDTH, "中" * (stager.NAME_WIDTH // 2 + 1)
        _, reported = self.sidebar(en=f"[{fits}](a.md) [b](b.md)", zh=f"[{long}](a.md) [b](b.md)")
        self.assertEqual(f"note     users/a.md has a name too long for one line of the sidebar: {long}\n", reported)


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
                '<img src="https://e.com/p.png"><img src="//e.com/p.png">'
            )
            (dist / "docs/a.html").write_text(f'{files}<h1 id="x">a</h1>{anchors}', encoding="utf-8")
            (dist / "docs/b.html").write_text('<h2 id="y">b</h2><h2 id="节">c</h2>', encoding="utf-8")
            (dist / "index.html").write_text("<p>home</p>")
            self.assertEqual(
                [
                    "/docs/a: no file at /gone.css",
                    "/docs/a: no file at /gone.ico",
                    "/docs/a: no file at /gone.js",
                    "/docs/a: no such heading on the page: /docs/b#z",
                    "/docs/a: no page at /docs/c",
                ],
                stager.dead_links(dist),
            )


if __name__ == "__main__":
    unittest.main()
