"""Oldman HTTPMethodView 认证边界测试。"""

from __future__ import annotations

import asyncio
import json
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from oldman_server.response import text

import oldman.conf as conf
from oldman.conf.schemas import DefaultSettings
from oldman.web.session import SessionData


class OldmanHTTPViewTest(unittest.TestCase):
    """验证组件 HTTP 基类的响应模式和权限协议。"""

    def setUp(self) -> None:
        # The login responses read the site's login page from the settings.
        self.enterContext(patch.dict(conf.__dict__, {"settings": DefaultSettings()}))

    def test_response_mode_prefers_query_parameter_then_accept_header(self) -> None:
        """response_mode 参数优先，缺省时才使用 Accept。"""
        from oldman.web.http import resolve_response_mode

        self.assertEqual(resolve_response_mode(make_request(args={"response_mode": "html"}, headers={"accept": "application/json"})), "html")
        self.assertEqual(resolve_response_mode(make_request(args={"response_mode": "json"}, headers={"accept": "text/html"})), "json")
        self.assertEqual(resolve_response_mode(make_request(headers={"accept": "application/json"})), "json")
        self.assertEqual(resolve_response_mode(make_request(headers={"accept": "text/html", "x-requested-with": "XMLHttpRequest"})), "html")

    def test_table_response_type_uses_shared_response_mode_resolution(self) -> None:
        """Table 局部响应也必须和 HTTPMethodView 使用同一套 response_mode 规则。"""
        from oldman.web.components.tables import BaseTableView

        table = BaseTableView()

        self.assertEqual(table.resolve_response_type(make_request(args={"response_mode": "json"}, headers={"accept": "text/html"})), "json")
        self.assertEqual(table.resolve_response_type(make_request(args={"response_mode": "html"}, headers={"accept": "application/json"})), "html")

    def test_build_login_url_preserves_path_and_query_string(self) -> None:
        """登录跳转 next 必须包含原始 path 和 query string。"""
        from oldman.web.http import build_login_url

        request = make_request(path="/channels-epg", query_string="page=2&q=bbc")

        self.assertEqual(build_login_url(request), "/login?next=%2Fchannels-epg%3Fpage%3D2%26q%3Dbbc")

    def test_the_login_page_defaults_to_the_site_setting(self) -> None:
        """No login_url given: the redirect and the JSON 401 both use `web.account.login_url`."""
        from oldman.web.http import authentication_required_response, build_login_url

        settings = DefaultSettings()
        settings.web.account.login_url = "/signin"
        with patch.dict(conf.__dict__, {"settings": settings}):
            self.assertEqual("/signin?next=%2Freports", build_login_url(make_request(path="/reports")))
            response = authentication_required_response(make_request(path="/reports"), "json")
        assert response.body is not None
        self.assertEqual("/signin", json.loads(response.body)["data"]["login_url"])

    def test_json_authentication_required_response_exposes_login_entry_only(self) -> None:
        """JSON 未登录响应由前端补充当前页面 next，不执行响应动作。"""
        from oldman.web.api.enums import ApiErrorCode
        from oldman.web.http import authentication_required_response

        response = authentication_required_response(make_request(headers={"accept": "application/json"}), "json")
        body = response.body
        assert body is not None
        payload = json.loads(body)

        self.assertEqual(response.status, 401)
        self.assertEqual(payload["error_code"], ApiErrorCode.AUTHENTICATION_REQUIRED)
        self.assertEqual(payload["data"], {"login_url": "/login"})
        self.assertEqual(payload["actions"], [])
        self.assertNotIn("action", payload)

    def test_oldman_xhr_html_authentication_response_is_json(self) -> None:
        """局部 HTML 请求不能收到可被误当成片段的登录页面。"""
        from oldman.web.http import authentication_required_response

        response = authentication_required_response(
            make_request(headers={"accept": "text/html", "x-requested-with": "XMLHttpRequest"}),
            "html",
        )
        assert response.body is not None

        self.assertEqual(response.status, 401)
        self.assertEqual(json.loads(response.body)["data"], {"login_url": "/login"})

    def test_html_authentication_required_response_redirects_to_login(self) -> None:
        """HTML 未登录响应必须返回 302 Location。"""
        from oldman.web.http import authentication_required_response

        response = authentication_required_response(make_request(path="/users"), "html")

        self.assertEqual(response.status, 302)
        self.assertEqual(response.headers["Location"], "/login?next=%2Fusers")

    def test_permission_denied_json_preserves_business_error(self) -> None:
        """JSON 权限错误仍为 403，HTML 页面由真实应用专项验证。"""
        from oldman.web.api.enums import ApiErrorCode
        from oldman.web.http import permission_denied_response

        json_response = asyncio.run(permission_denied_response(make_request(headers={"accept": "application/json"}), "json", message="Custom denied"))
        json_body = json_response.body
        assert json_body is not None
        payload = json.loads(json_body)
        self.assertEqual(json_response.status, 403)
        self.assertEqual(payload["error_code"], ApiErrorCode.PERMISSION_DENIED)
        self.assertEqual(payload["message"], "Custom denied")

    def test_view_without_permissions_dispatches_sync_get_and_post(self) -> None:
        """默认不要求登录；同步返回值和 POST 分派必须可用。"""
        from oldman.web.http import HTTPMethodView

        class DemoView(HTTPMethodView):
            def get(self, request):
                return text("get-ok")

            def post(self, request):
                return text("post-ok")

        self.assertEqual(asyncio.run(DemoView().dispatch_request(make_request(method="GET"))).body, b"get-ok")
        self.assertEqual(asyncio.run(DemoView().dispatch_request(make_request(method="POST"))).body, b"post-ok")

    def test_head_request_falls_back_to_get(self) -> None:
        """只实现 get 时 HEAD 请求应沿用服务器的 GET fallback。"""
        from oldman.web.http import HTTPMethodView

        class DemoView(HTTPMethodView):
            def get(self, request):
                return text("head-ok")

        response = asyncio.run(DemoView().dispatch_request(make_request(method="HEAD")))

        self.assertEqual(response.body, b"head-ok")

    def test_head_without_get_uses_the_standard_unsupported_method_diagnostic(self) -> None:
        """A missing HEAD fallback should not leak an accidental AttributeError."""
        from oldman.web.http import HTTPMethodView

        class HeadlessView(HTTPMethodView):
            pass

        with self.assertRaisesRegex(NotImplementedError, "HEAD is not supported"):
            asyncio.run(HeadlessView().dispatch_request(make_request(method="HEAD")))

    def test_other_missing_method_uses_the_same_diagnostic(self) -> None:
        """Unsupported methods share one explicit endpoint-definition error."""
        from oldman.web.http import HTTPMethodView

        class GetOnlyView(HTTPMethodView):
            def get(self, request):
                return text("ok")

        with self.assertRaisesRegex(NotImplementedError, "POST is not supported"):
            asyncio.run(GetOnlyView().dispatch_request(make_request(method="POST")))

    def test_sign_in_flag_and_permission_hook_gate_dispatch(self) -> None:
        """require_authenticated 走登录协议(401),staff 这类规则写在 check_permission 里(403)。"""
        from oldman.web.authentication import request_user
        from oldman.web.http import HTTPMethodView

        class StaffView(HTTPMethodView):
            require_authenticated = True

            async def check_permission(self, request, *, method_name: str, route_kwargs: dict[str, object]):
                return request_user(request).is_staff, None

            async def get(self, request):
                return text("ok")

        unauthenticated = asyncio.run(StaffView().dispatch_request(make_request(headers={"accept": "application/json"})))
        self.assertEqual(unauthenticated.status, 401)

        non_staff = asyncio.run(StaffView().dispatch_request(make_request(session=authenticated_session(), headers={"accept": "application/json"})))
        self.assertEqual(non_staff.status, 403)

        staff = asyncio.run(StaffView().dispatch_request(make_request(session=authenticated_session(is_staff=True))))
        self.assertEqual(staff.body, b"ok")

    def test_check_permission_hook_denies_with_its_message(self) -> None:
        """check_permission 返回 False 时必须走 on_permission_denied,并带上它给的消息。"""
        from oldman.web.http import HTTPMethodView

        class DeniedView(HTTPMethodView):
            require_authenticated = True
            response_mode = "json"

            async def check_permission(self, request, *, method_name: str, route_kwargs: dict[str, object]):
                self.seen = (method_name, route_kwargs)
                return False, "Custom denied"

            async def get(self, request, item_id: int):
                return text("never")

        view = DeniedView()
        response = asyncio.run(view.dispatch_request(make_request(session=authenticated_session(is_staff=True)), item_id=12))
        payload = json.loads(response.body)

        self.assertEqual(response.status, 403)
        self.assertEqual(payload["message"], "Custom denied")
        self.assertEqual(view.seen, ("get", {"item_id": 12}))

    def test_a_denial_hook_without_a_response_is_an_error_not_a_pass(self) -> None:
        """Before the handler, None means go on; a refusal hook that returns None must not let the request through."""
        from oldman.web.http import HTTPMethodView

        handled: list[str] = []

        class CarelessView(HTTPMethodView):
            async def check_permission(self, request, *, method_name: str, route_kwargs: dict[str, object]):
                return False, None

            # The mistake under test: a refusal hook that returns no response.
            async def on_permission_denied(self, request, response_mode, *, message: str, method_name: str):  # pyrefly: ignore[bad-override]
                return None

            async def get(self, request):
                handled.append("get")
                return text("never")

        with self.assertRaisesRegex(RuntimeError, "on_permission_denied returned no response"):
            asyncio.run(CarelessView().dispatch_request(make_request()))
        self.assertEqual([], handled)

    def test_a_table_answers_a_denial_with_the_message_it_was_given(self) -> None:
        """Tables dropped the check's message and always said "Permission denied"; charts and views kept it."""
        from oldman.web.components.tables import BaseTableView

        class ClosedTable(BaseTableView):
            columns = ("id",)
            require_authenticated = True

            async def check_permission(self, request, *, method_name: str, route_kwargs: dict[str, object]):
                return False, "Reports are closed today"

        request = make_request(session=authenticated_session(is_staff=True), headers={"accept": "application/json"})
        response = asyncio.run(ClosedTable().dispatch_request(request))
        payload = json.loads(response.body)

        self.assertEqual(403, response.status)
        self.assertEqual("Reports are closed today", payload["message"])
        self.assertEqual({"table": "Reports are closed today"}, payload["data"]["errors"])

    def test_table_chart_and_select_endpoints_use_oldman_http_view(self) -> None:
        """Table/Chart/Select endpoint 必须统一经过 HTTPMethodView。"""
        from oldman.web.components.charts.views import BaseChartView
        from oldman.web.components.selects import SelectProviderView
        from oldman.web.components.tables import BaseTableView
        from oldman.web.http import HTTPMethodView

        # The framework's floor is a signed-in user; staff is the endpoint's to require.
        self.assertTrue(issubclass(BaseTableView, HTTPMethodView))
        self.assertTrue(BaseTableView.require_authenticated)
        self.assertFalse(hasattr(BaseTableView, "require_staff"))

        self.assertTrue(issubclass(BaseChartView, HTTPMethodView))
        self.assertTrue(BaseChartView.require_authenticated)
        self.assertFalse(hasattr(BaseChartView, "require_staff"))
        self.assertEqual(BaseChartView.response_mode, "json")

        self.assertTrue(issubclass(SelectProviderView, HTTPMethodView))
        self.assertTrue(SelectProviderView.require_authenticated)
        self.assertFalse(hasattr(SelectProviderView, "require_staff"))
        self.assertEqual(SelectProviderView.response_mode, "json")

    def test_a_signed_in_user_who_is_not_staff_reaches_a_table_unless_it_asks_for_staff(self) -> None:
        """A dashboard admits every active user; a table that wants staff says so in check_permission."""
        from oldman.web.authentication import request_user
        from oldman.web.components.tables import BaseTableView

        class OpenTable(BaseTableView):
            columns = ("id",)

            async def get(self, request, **route_kwargs: object):
                return text("rows")

        class StaffTable(OpenTable):
            async def check_permission(self, request, *, method_name: str, route_kwargs: dict[str, object]):
                return request_user(request).is_staff, None

        ordinary = make_request(session=authenticated_session(is_staff=False), headers={"accept": "application/json"})
        self.assertEqual(200, asyncio.run(OpenTable().dispatch_request(ordinary)).status)
        self.assertEqual(403, asyncio.run(StaffTable().dispatch_request(ordinary)).status)

    def test_unauthenticated_component_endpoints_return_login_protocol_before_business_logic(self) -> None:
        """未登录请求不能进入组件业务逻辑，应直接返回 401 登录入口。"""
        from oldman.web.components.charts.views import BaseChartView
        from oldman.web.components.selects import SelectProviderView
        from oldman.web.components.tables import BaseTableView

        table_response = asyncio.run(BaseTableView().dispatch_request(make_request(headers={"accept": "application/json"})))
        table_payload = json.loads(table_response.body)
        self.assertEqual(table_response.status, 401)
        self.assertEqual(table_payload["data"], {"login_url": "/login"})
        self.assertEqual(table_payload["actions"], [])

        chart_response = asyncio.run(BaseChartView().dispatch_request(make_request(headers={"accept": "application/json"})))
        chart_payload = json.loads(chart_response.body)
        self.assertEqual(chart_response.status, 401)
        self.assertEqual(chart_payload["data"], {"login_url": "/login"})
        self.assertEqual(chart_payload["actions"], [])

        select_response = asyncio.run(
            SelectProviderView(secret_key="secret").dispatch_request(make_request(headers={"accept": "application/json"}), provider_name="channels")
        )
        select_payload = json.loads(select_response.body)
        self.assertEqual(select_response.status, 401)
        self.assertEqual(select_payload["data"], {"login_url": "/login"})
        self.assertEqual(select_payload["actions"], [])


def authenticated_session(*, is_staff: bool = False) -> SessionData:
    """构造真实的强类型登录 Session。"""
    return SessionData(
        user_id=42,
        username="alex",
        is_active=True,
        is_staff=is_staff,
    )


class Args(dict):
    """Server request.args 兼容对象。"""

    def getlist(self, key: str):
        """返回参数列表。"""
        value = self.get(key)
        if value is None:
            return []
        return value if isinstance(value, list) else [value]


class DenialMessageTranslationTest(unittest.TestCase):
    """Denials the web layer writes itself answer in the request's language, not in literal English."""

    def setUp(self) -> None:
        from pathlib import Path

        from babel.support import Translations

        from oldman.i18n import bind_translations, reset_translations

        locales = Path(__file__).resolve().parents[1] / "oldman/locales"
        token = bind_translations(Translations.load(str(locales), ["zh_Hans"]))
        self.addCleanup(reset_translations, token)
        self.enterContext(patch.dict(conf.__dict__, {"settings": DefaultSettings()}))

    @staticmethod
    def message(response) -> str:
        return json.loads(response.body)["message"]

    def test_the_components_request_errors_are_translated(self) -> None:
        """Tables, charts and selects built their request errors as English f-strings."""
        from oldman.web.components.charts.exceptions import ChartInvalidRequest
        from oldman.web.components.selects.providers import SelectInvalidRequest, read_positive_int_arg
        from oldman.web.components.tables import BaseTableView
        from oldman.web.components.tables.views import TableInvalidRequest
        from tests.test_backend_chart_components import DemoChartView, make_chart_request

        class Articles(BaseTableView):
            columns = ("id",)

        table = Articles()
        with self.assertRaisesRegex(TableInvalidRequest, "未知的表格排序字段：nope"):
            table.resolve_ordering(table.build_table_request(make_request(args={"sort": "nope"}), route_kwargs={}))
        chart_request = DemoChartView().build_chart_request(make_chart_request(args={"range": ["week"]}), route_kwargs={})
        with self.assertRaisesRegex(ChartInvalidRequest, "未知的图表时间范围：week"):
            chart_request.range_days()
        with self.assertRaisesRegex(SelectInvalidRequest, "整数参数无效：page"):
            read_positive_int_arg({"page": "x"}, "page", default=1)

    def test_every_denial_the_framework_writes_is_translated(self) -> None:
        from oldman_server import Forbidden

        from oldman.web.auth import require_perm, staff_required
        from oldman.web.components.tables import BaseTableView
        from oldman.web.http import HTTPMethodView, authentication_required_response, permission_denied_response
        from tests.test_backend_chart_components import DeniedChartView, make_chart_request
        from tests.test_oldman_web_permissions import Reports, request_for, staff

        json_headers = {"accept": "application/json"}
        ordinary = SessionData(user_id=5, is_active=True, is_staff=False)

        class StaffOnlyView(HTTPMethodView):
            async def check_permission(self, request, *, method_name: str, route_kwargs: dict[str, object]):
                from oldman.web.authentication import request_user

                return request_user(request).is_staff, None

            async def get(self, request):
                return text("ok")

        class DeniedTable(BaseTableView):
            columns = ("id",)

            async def check_auth(self, table_request) -> bool:
                return False

        @staff_required()
        async def staff_page(request):
            return text("ok")

        self.assertEqual("需要登录", self.message(authentication_required_response(make_request(headers=json_headers), "json")))
        self.assertEqual("没有权限", self.message(asyncio.run(permission_denied_response(make_request(headers=json_headers), "json"))))

        async def open_staff_view():
            return await StaffOnlyView.as_view()(make_request(headers=json_headers, session=ordinary))

        self.assertEqual("没有权限", self.message(asyncio.run(open_staff_view())))
        self.assertEqual("没有权限", self.message(asyncio.run(DeniedTable().get(make_request(headers=json_headers)))))
        self.assertEqual("没有权限", self.message(asyncio.run(DeniedChartView().get(make_chart_request()))))

        async def open_staff_page():
            return await staff_page(make_request(headers=json_headers, session=ordinary))

        self.assertEqual("需要工作人员权限", self.message(asyncio.run(open_staff_page())))
        with self.assertRaises(Forbidden) as raised:
            asyncio.run(require_perm(request_for(staff()), Reports.view))
        self.assertEqual("没有权限", raised.exception.args[0])

    def test_the_other_errors_the_framework_writes_are_translated(self) -> None:
        from unittest.mock import AsyncMock, patch

        from oldman_server import Forbidden
        from oldman_server.exceptions import NotFound, ServiceUnavailable
        from redis.exceptions import ConnectionError as RedisConnectionError

        from oldman.apps.admin.model_admin import InvalidAdminObjectId
        from oldman.apps.admin.site import load_admin_object
        from oldman.web.auth import has_perm
        from oldman.web.security.csrf.decorators import enforce_csrf
        from tests.test_oldman_web_permissions import STORE, Reports, request_for, staff

        tokenless = SimpleNamespace(get_token_from_request=lambda request: None)
        with self.assertRaises(Forbidden) as refused:
            enforce_csrf(tokenless, make_request(method="POST", headers={"accept": "application/json"}))  # type: ignore[arg-type]
        self.assertEqual("缺少 CSRF 令牌", refused.exception.args[0])

        admin = SimpleNamespace(get_object=AsyncMock(side_effect=InvalidAdminObjectId("x")), verbose_name="角色")
        with self.assertRaises(NotFound) as missing:
            asyncio.run(load_admin_object(admin, None, "x"))  # type: ignore[arg-type]
        self.assertEqual("找不到角色 x", missing.exception.args[0])

        with patch(STORE, AsyncMock(side_effect=RedisConnectionError("down"))), self.assertRaises(ServiceUnavailable) as down:
            asyncio.run(has_perm(request_for(staff(3)), Reports.view))
        self.assertEqual("权限存储暂时不可用", down.exception.args[0])


def make_request(
    *,
    method: str = "GET",
    args: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    path: str = "/demo",
    query_string: str = "",
    session: SessionData | None = None,
) -> Any:
    """Build a request double for HTTPMethodView tests: the attributes the views read, typed loosely as a Request stand-in.

    构造 HTTPMethodView 测试请求。
    """
    return SimpleNamespace(
        method=method,
        args=Args(args or {}),
        headers=headers or {},
        path=path,
        query_string=query_string,
        ctx=SimpleNamespace(session=session),
    )


if __name__ == "__main__":
    unittest.main()
