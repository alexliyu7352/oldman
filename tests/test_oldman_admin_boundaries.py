"""Oldman Admin boundary tests."""

from __future__ import annotations

import ast
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_FORMS = ROOT / "oldman" / "web" / "components" / "forms"
_ADMIN_MAIN = ROOT / "frontend" / "apps" / "admin" / "src" / "main.ts"

#: Values written into data-om-component that are not literals, by the module under the forms package that writes
#: them, with the components they can name: the form's own component is chosen by whoever renders the form, "form"
#: unless they say otherwise.
_COMPUTED_COMPONENTS = {("renderers.py", "component_name or None"): {"form"}}

#: The attribute itself; a longer name such as data-om-component-state is another attribute.
_ATTRIBUTE = re.compile(r"data-om-component(?![\w-])")
_NAMED_IN_MARKUP = re.compile(r'data-om-component="([a-z-]+)"')

_ADMIN_LOADERS_START = "componentLoaders: createDashboardCrudComponentLoaders({"

#: The one loader shape the guard reads, as the message of a failure names it.
_ADMIN_LOADER_SHAPE = '<name>: async () => (await import("oldman-web/components/<name>")).<Export> (or oldman-web/dashboard/<name>)'

#: An entry of that object in that shape, loading the oldman-web module named after the component. It starts the
#: object, a line or follows a comma: loader text after anything else on its line (``$upload:``, a ``{`` opened on that
#: line, a string) does not count. Spaces and line breaks between its parts, and either quote style, are allowed.
_ADMIN_LOADER = re.compile(
    r"""(?:\A|^|,)\s*["']?(?P<name>[a-z-]+)["']?\s*:\s*async\s*\(\s*\)\s*=>\s*\(\s*await\s+import\s*\(\s*"""
    r"""["']oldman-web/(?:components|dashboard)/(?P=name)["']\s*\)\s*\)\s*\.\s*\w+""",
    re.MULTILINE,
)

#: A string literal, kept, or a comment, removed: a string is matched first, so "image/*" or "https://..." is no comment.
_TS_STRING_OR_COMMENT = re.compile(r"""("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|/\*.*?\*/|//[^\n]*""", re.DOTALL)


def _named_in_markup(text: str, where: str) -> set[str]:
    """The components a piece of markup names; each mention of the attribute must be a literal ``="<name>"``."""
    named = _NAMED_IN_MARKUP.findall(text)
    if len(_ATTRIBUTE.findall(text)) != len(named):
        raise AssertionError(f'{where}: names a component in a way this scan cannot read; write data-om-component="<name>"')
    return set(named)


def _emitted_components(path: Path) -> set[str]:
    """The components one module's code writes into ``data-om-component``.

    A string holding markup is read like a template. For the bare attribute name, a dict entry, a call given the
    name and a value (``setdefault()``), or an item assignment writes it; a set member, a comparison, an item read or
    a call given the name alone, without keyword arguments, reads it. Any other use of the name, or a written value
    that is neither a literal nor in ``_COMPUTED_COMPONENTS`` for this module, fails the test, so a new way of
    writing it cannot pass unread. A name assembled from pieces (``"data-om-" + "component"``) is not seen; the
    framework does not write it that way.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    module = path.relative_to(_FORMS).as_posix()
    emitted: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str) and _ATTRIBUTE.search(node.value)):
            continue
        where = f"{path.relative_to(ROOT)}:{node.lineno}"
        if node.value != "data-om-component":
            emitted |= _named_in_markup(node.value, where)
            continue
        parent = parents[node]
        if isinstance(parent, ast.Dict):
            value = parent.values[parent.keys.index(node)]
        elif isinstance(parent, ast.Call) and parent.args and parent.args[0] is node:
            if len(parent.args) == 1:
                if parent.keywords:
                    raise AssertionError(f"{where}: data-om-component goes to a call with keyword arguments, which this scan cannot read")
                continue
            value = parent.args[1]
        elif isinstance(parent, ast.Subscript) and isinstance(parent.ctx, ast.Store):
            assignment = parents[parent]
            if not isinstance(assignment, ast.Assign):
                raise AssertionError(f"{where}: data-om-component is written in a way this scan cannot read")
            value = assignment.value
        elif isinstance(parent, (ast.Set, ast.Compare, ast.Subscript)):
            continue
        else:
            raise AssertionError(f"{where}: data-om-component is used in a way this scan cannot read")
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            emitted.add(value.value)
        elif (module, ast.unparse(value)) in _COMPUTED_COMPONENTS:
            emitted |= _COMPUTED_COMPONENTS[(module, ast.unparse(value))]
        else:
            raise AssertionError(f"{where}: data-om-component gets {ast.unparse(value)}, which this scan cannot name")
    return emitted


def _admin_loaded_components() -> set[str]:
    """The components Admin's main.ts registers: the entries of the object it gives
    ``createDashboardCrudComponentLoaders``, comments removed, each importing the oldman-web module named after it.
    Only ``_ADMIN_LOADER_SHAPE`` is read: a loader written another way (``import(...).then(...)``) counts as missing.
    A loader on its own line inside a conditional spread (``...(flag ? {`` above it) still counts although Admin may not
    register it, and the typecheck accepts it too; main.ts has no conditional loaders.

    The built bundle cannot tell this: the login page in the same entry loads ``form`` on its own, and a module
    bundled into the entry, such as ``feedback``, has no chunk of its own."""
    source = _TS_STRING_OR_COMMENT.sub(lambda match: match[1] or "", _ADMIN_MAIN.read_text(encoding="utf-8"))
    if source.count(_ADMIN_LOADERS_START) != 1:
        raise AssertionError(f"Admin's main.ts must give its loaders to {_ADMIN_LOADERS_START} exactly once")
    loaders = source.split(_ADMIN_LOADERS_START, 1)[1].split("})", 1)[0]
    return {match["name"] for match in _ADMIN_LOADER.finditer(loaders)}


class OldmanAdminBoundaryTest(unittest.TestCase):
    """验证内置 Admin 的包边界。"""

    def test_oldman_web_and_db_do_not_depend_on_admin(self) -> None:
        """oldman.web 和 oldman.db 不能反向导入内置 Admin 应用。"""
        for package_dir in (ROOT / "oldman" / "web", ROOT / "oldman" / "db"):
            source = "\n".join(path.read_text(encoding="utf-8") for path in package_dir.rglob("*.py"))
            self.assertNotIn("from oldman.apps.admin", source, f"{package_dir} must not import oldman.apps.admin")
            self.assertNotIn("import oldman.apps.admin", source, f"{package_dir} must not import oldman.apps.admin")

    def test_admin_is_not_an_extra_or_standalone_dashboard_package(self) -> None:
        """内置 Admin 不应表现为 Python extra 或独立 dashboard npm 包。"""
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        admin_package = json.loads((ROOT / "frontend" / "apps" / "admin" / "package.json").read_text(encoding="utf-8"))

        self.assertNotIn("oldman[admin]", pyproject)
        self.assertNotIn("[project.optional-dependencies]", pyproject)
        self.assertEqual("oldman-admin", admin_package["name"])
        self.assertTrue(admin_package["private"])
        self.assertNotEqual("@oldman/dashboard", admin_package["name"])

    def test_admin_frontend_consumes_oldman_web_public_entries(self) -> None:
        """Admin 前端必须通过 oldman-web 入口消费框架能力。"""
        source = (ROOT / "frontend" / "apps" / "admin" / "src" / "main.ts").read_text(encoding="utf-8")
        css_source = (ROOT / "frontend" / "apps" / "admin" / "src" / "admin.css").read_text(encoding="utf-8")

        self.assertIn('from "oldman-web/core"', source)
        self.assertIn('from "oldman-web/dashboard"', source)
        self.assertIn("createDashboardCrudComponentLoaders", source)
        self.assertIn("componentLoaders: createDashboardCrudComponentLoaders({", source)
        self.assertIn('"table-filter-form"', source)
        self.assertIn('"date-time-picker"', source)
        self.assertIn('"form-validator"', source)
        self.assertIn("feedback:", source)
        self.assertIn('form: async () => (await import("oldman-web/components/form")).Form', source)
        self.assertNotIn("form-modal", source)
        self.assertIn(
            'modal: async () => (await import("oldman-web/dashboard/modal")).DashboardModal',
            source,
        )
        self.assertIn('feedback: async () => (await import("oldman-web/dashboard/feedback")).DashboardFeedback', source)
        self.assertNotIn("class AdminFormModal", source)
        self.assertFalse((ROOT / "frontend" / "packages" / "oldman-web" / "src" / "components" / "form-modal.ts").exists())
        self.assertFalse((ROOT / "frontend" / "packages" / "oldman-web" / "src" / "dashboard" / "form-modal.ts").exists())
        self.assertIn("dropdown:", source)
        # Startup, the empty notification state and the login redirect come from oldman-web's startDashboard.
        self.assertIn("startDashboard({", source)
        self.assertNotIn("emptyNotificationTemplate", source)
        self.assertNotIn("/login", source)
        self.assertIn('"oldman-web/styles/tailwind.css"', css_source)
        self.assertNotIn('"oldman-web/components/sidebar-menu"', source)
        self.assertNotIn("@app/", source)

        admin_base = (ROOT / "oldman" / "apps" / "admin" / "templates" / "admin" / "base.html").read_text(encoding="utf-8")
        self.assertIn('<meta name="oldman-admin-base" content="{{ admin_prefix }}">', admin_base)

    def test_admin_loads_every_component_the_framework_forms_render(self) -> None:
        """Admin ships a built frontend that projects do not compile, so a form field in a customised Admin form works
        only if Admin already loads the component the field renders.

        A loader commented out, importing another module or left in an object nothing uses does not count. The full
        gate covers the rest: its package check keeps the committed bundle equal to a fresh build of main.ts, and the
        Admin typecheck refuses a loader whose export is not a component."""
        emitted: set[str] = set()
        for path in sorted((ROOT / "oldman" / "web" / "templates" / "oldman" / "forms").rglob("*.html")):
            emitted |= _named_in_markup(path.read_text(encoding="utf-8"), str(path.relative_to(ROOT)))
        for path in sorted(_FORMS.rglob("*.py")):
            emitted |= _emitted_components(path)

        self.assertLessEqual({"upload", "tags-input", "select", "form"}, emitted)
        self.assertEqual(
            set(),
            emitted - _admin_loaded_components(),
            f"Admin's main.ts registers no loader for these; a loader counts when written as {_ADMIN_LOADER_SHAPE}",
        )

    def test_admin_uses_framework_dashboard_ui_ownership(self) -> None:
        """Admin 只能拥有场景组合，不能维护第二套 Dashboard 基础组件。"""
        admin_css = (ROOT / "frontend" / "apps" / "admin" / "src" / "admin.css").read_text(encoding="utf-8")
        shared_css = (ROOT / "frontend" / "packages" / "oldman-web" / "src" / "styles" / "tailwind.css").read_text(encoding="utf-8")

        self.assertIn("oldman-web/styles/tailwind.css", admin_css)
        self.assertNotIn(".om-table {", admin_css)
        self.assertNotIn(".oldman-sidebar {", admin_css)
        self.assertIn('@source inline("{sm:,md:,lg:,xl:}col-span-', shared_css)

        list_template = (ROOT / "oldman" / "apps" / "admin" / "templates" / "admin" / "model" / "list.html").read_text(encoding="utf-8")
        table_adapter = (ROOT / "oldman" / "apps" / "admin" / "table.py").read_text(encoding="utf-8")
        self.assertIn("table_html", list_template)
        self.assertNotIn("<table", list_template)
        self.assertIn("SQLAlchemyTableView", table_adapter)
        self.assertIn("TailwindTableRenderer", table_adapter)

        form_template = (ROOT / "oldman" / "apps" / "admin" / "templates" / "admin" / "model" / "form.html").read_text(encoding="utf-8")
        model_admin_source = (ROOT / "oldman" / "apps" / "admin" / "model_admin.py").read_text(encoding="utf-8")
        self.assertIn("form_html", form_template)
        self.assertNotIn("{% for field in fields %}", form_template)
        self.assertIn("TailwindModelForm", model_admin_source)

        admin_base = (ROOT / "oldman" / "apps" / "admin" / "templates" / "admin" / "base.html").read_text(encoding="utf-8")
        self.assertIn('{% extends "oldman/dashboard/base.html" %}', admin_base)

    def test_admin_site_owns_login_routes_without_business_auth_views(self) -> None:
        """内置 Admin 必须有自己的登录闭环，不依赖业务侧 /login。"""
        source = (ROOT / "oldman" / "apps" / "admin" / "site.py").read_text(encoding="utf-8")

        self.assertIn("login_path = admin_login_path(prefix)", source)
        # The Admin's login is the shared LoginFlow at its own path; staff is the Admin's rule on top
        # of the active-account floor every login has.
        self.assertIn("LoginFlow(", source)
        self.assertIn("login_path=login_path", source)
        self.assertIn("has_staff_access(", source)
        self.assertIn("login_flow.register_routes(", source)
        # Credentials go through the configured login backends, and the session steps are the framework's.
        login_helpers = (ROOT / "oldman" / "web" / "auth" / "login.py").read_text(encoding="utf-8")
        self.assertIn("authenticate_credentials(", login_helpers)
        self.assertIn("login_user(", login_helpers)
        self.assertIn("logout_user(", login_helpers)
        self.assertIn("session_data_for_user(", login_helpers)
        self.assertIn("exclusive_login(", login_helpers)
        self.assertIn("logout_session(", login_helpers)
        # A refusal names the Admin's own login page: a JSON request gets 401 with that login_url.
        self.assertIn("access_denied_response(request, login_url=login_path)", source)
        http_helpers = (ROOT / "oldman" / "web" / "http.py").read_text(encoding="utf-8")
        self.assertIn("ApiErrorCode.AUTHENTICATION_REQUIRED", http_helpers)
        self.assertIn('data={"login_url": login_url}', http_helpers)
        self.assertIn("status=401", http_helpers)
        self.assertNotIn('redirect("/login")', source)

    def test_admin_user_modals_reuse_source_validation_and_feedback_contracts(self) -> None:
        """Admin user actions must keep the source FormValidator and page Feedback composition."""
        template_root = ROOT / "oldman" / "apps" / "admin" / "templates" / "admin" / "model"
        list_template = (template_root / "list.html").read_text(encoding="utf-8")
        auth_partials = ROOT / "oldman" / "web" / "templates" / "oldman" / "auth" / "partials"
        password_template = (auth_partials / "password_form.html").read_text(encoding="utf-8")
        delete_template = (auth_partials / "user_delete_form.html").read_text(encoding="utf-8")

        self.assertIn('data-om-component="feedback"', list_template)
        self.assertNotIn("form-modal", list_template)
        # The three row modals come from one shared partial the dashboard's user page includes too.
        self.assertIn('{% include "oldman/auth/partials/user_modals.html" %}', list_template)
        user_modals = (auth_partials / "user_modals.html").read_text(encoding="utf-8")
        self.assertIn('"user-delete-modal"', user_modals)
        self.assertIn('data-om-component="form"', password_template)
        self.assertIn('data-om-component="form-validator"', password_template)
        self.assertIn("data-om-form-validate", password_template)
        self.assertIn('data-om-form-mode="json"', password_template)
        self.assertIn('data-om-component="form"', delete_template)
        self.assertIn('data-om-form-mode="json"', delete_template)
        self.assertIn("data-om-form-message", delete_template)
        self.assertIn("data-om-modal-close", delete_template)

    def test_admin_model_templates_do_not_assume_an_id_primary_key(self) -> None:
        """Form actions must use ModelAdmin identity metadata for custom keys."""
        template_root = ROOT / "oldman" / "apps" / "admin" / "templates" / "admin" / "model"
        form_template = (template_root / "form.html").read_text(encoding="utf-8")

        self.assertIn("model_admin.get_object_url(object", form_template)
        self.assertNotIn("object.id", form_template)

    def test_delete_confirmation_cancel_uses_shared_history_contract(self) -> None:
        """删除确认页 Cancel 必须后退，并保留列表地址作为无历史 fallback。"""
        source = (ROOT / "oldman" / "apps" / "admin" / "templates" / "admin" / "model" / "confirm_delete.html").read_text(encoding="utf-8")

        self.assertIn("data-om-history-back", source)
        self.assertIn('data-om-history-fallback="{{ admin_prefix }}/{{ model_admin.model_path }}"', source)
