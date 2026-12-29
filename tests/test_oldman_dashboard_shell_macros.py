"""Dashboard shell macros that projects call from their own sidebar templates."""

from __future__ import annotations

import unittest
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from oldman.web.template import template_globals

TEMPLATES = Path(__file__).resolve().parents[1] / "oldman/web/templates"


def render(call: str) -> str:
    environment = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=True)
    template_globals(environment)["_"] = lambda message: message
    source = '{% from "oldman/dashboard/partials/shell.html" import sidebar_menu_item %}' + call
    return environment.from_string(source).render()


class ShellPageTest(unittest.TestCase):
    def test_the_skip_link_leads_to_the_main_area_also_inside_the_main_frame(self) -> None:
        environment = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=True)
        template_globals(environment).update({"_": lambda message: message, "site_name": lambda: "Site"})
        page = """{% extends "oldman/dashboard/base.html" %}{% from "oldman/dashboard/partials/shell.html" import dashboard_main_frame with context %}
            {% block dashboard_preloader %}{% endblock %}{% block dashboard_footer %}{% endblock %}
            {% block content %}<p>here</p>{% endblock %}"""
        framed = page + "{% block dashboard_content %}{% call dashboard_main_frame() %}{{ super() }}{% endcall %}{% endblock %}"
        for source in (page, framed):
            html = environment.from_string(source).render()
            body = html[html.index("<body") :]
            self.assertIn('href="#oldman-content" data-om-skip-link>', body)
            self.assertLess(body.index('href="#oldman-content"'), body.index('id="layout-wrapper"'))  # the first stop of the Tab key
            main = body[body.index("<main") : body.index("</main>")]
            self.assertEqual(1, body.count("<main"))
            self.assertIn('id="oldman-content"', main)
            self.assertIn('tabindex="-1"', main)
            self.assertIn("<p>here</p>", main)
            self.assertEqual(source is framed, "<turbo-frame" in body)


class SidebarMenuItemTest(unittest.TestCase):
    def test_a_link_that_leaves_the_shell_opens_as_a_whole_page(self) -> None:
        # The built-in Admin has its own layout and assets; swapped into the main Frame it would break.
        self.assertIn('href="/admin" data-turbo="false"', render('{{ sidebar_menu_item("/admin", "Admin", turbo=false) }}'))
        self.assertNotIn("data-turbo", render('{{ sidebar_menu_item("/users", "Users", active=true) }}'))


if __name__ == "__main__":
    unittest.main()
