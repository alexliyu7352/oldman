"""The request authentication pipeline and the permission checks that read it."""

from __future__ import annotations

import asyncio
import inspect
import unittest
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from oldman_server import OldmanServer
from oldman_server.response import json, text

import oldman.conf as conf
from oldman.auth import Permission, PermissionSet
from oldman.conf.schemas import DefaultSettings
from oldman.web.authentication import (
    ANONYMOUS_USER,
    Authentication,
    RequestUser,
    SessionAuthentication,
    authenticate_request,
    exempt_from_csrf,
    install_authentication,
    record_authentication,
    request_user,
    resolve_authenticators,
    session_authentication,
    user_from_session,
)
from oldman.web.request import existing_context
from oldman.web.session import SessionData
from tests.test_backend_http_view import make_request as view_request
from tests.test_oldman_web_auth_decorators import make_request as decorator_request
from tests.test_oldman_web_auth_decorators import run_async

STAFF = RequestUser(id=7, username="ops", is_staff=True)
ROOT = RequestUser(id=7, username="root", is_staff=True, is_superuser=True)


class HeaderAuthentication:
    """A non-session method standing in for a bearer token: not ambient, recognized by a header."""

    name = "header"

    def __init__(self, user: RequestUser = STAFF, header: str = "x-test-user") -> None:
        self.user = user
        self.header = header

    async def authenticate(self, request: Any) -> Authentication | None:
        if request.headers.get(self.header) is None:
            return None
        return Authentication(method=self.name, user=self.user, ambient=False)


class NeverAuthentication:
    name = "never"

    async def authenticate(self, request: Any) -> Authentication | None:
        del request
        return None


class UnaskedAuthentication:
    """A method that must not be asked."""

    name = "unasked"

    def authenticate(self, request: Any) -> None:
        raise AssertionError(f"asked about {request}")


class CountingAuthentication(HeaderAuthentication):
    """The header method, counting how often it is asked."""

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self.asked = 0

    async def authenticate(self, request: Any) -> Authentication | None:
        self.asked += 1
        return await super().authenticate(request)


class CountedHeaders(dict[str, str]):
    """Headers that may be looked up one by one; asking for all of them is what the server charges for."""

    def __len__(self) -> int:
        raise AssertionError("the request's headers were all copied")


async def asked(method: Any, request: Any) -> Authentication | None:
    """What one method makes of a request, whether or not it had to wait."""
    found = method.authenticate(request)
    return await found if inspect.isawaitable(found) else found


def signed_in_session(*, is_staff: bool = False, is_superuser: bool = False) -> SessionData:
    return SessionData(user_id=3, username="alice", is_active=True, is_staff=is_staff, is_superuser=is_superuser)


def with_session(app: OldmanServer, make: Callable[[], SessionData]) -> None:
    """Put a session on every request, as the Session middleware would."""

    @app.on_request
    async def open_session(request):
        request.ctx.session = make()


def serve(test: unittest.TestCase, app: OldmanServer, *requests: dict[str, Any]) -> list[Any]:
    """The answers of ``app`` to these requests, one after the other."""
    test.addCleanup(OldmanServer.unregister_app, app)
    return [getattr(app.test_client, request.pop("method", "get"))(request.pop("url"), **request)[1] for request in requests]


def authenticated_by_header(request: Any, user: RequestUser = STAFF) -> Any:
    """Record what the pipeline would for a header credential, beside an anonymous session."""
    request.ctx.session = SessionData()
    record_authentication(request, Authentication(method="header", user=user, ambient=False))
    return request


class RequestUserTest(unittest.TestCase):
    def test_anonymous_has_no_permission_at_all(self) -> None:
        self.assertEqual(
            (None, False, True, False, False, False),
            (
                ANONYMOUS_USER.id,
                ANONYMOUS_USER.is_authenticated,
                ANONYMOUS_USER.is_anonymous,
                ANONYMOUS_USER.is_active,
                ANONYMOUS_USER.is_staff,
                ANONYMOUS_USER.is_superuser,
            ),
        )

    def test_a_session_whose_values_changed_is_another_user(self) -> None:
        """Users are remembered by their values, so a right that was taken away is gone with the next request."""
        before, again, after = (user_from_session(signed_in_session(is_staff=staff)) for staff in (True, True, False))
        self.assertEqual((True, True, False), (before.is_staff, again.is_staff, after.is_staff))
        self.assertIs(before, again)
        first, second = session_authentication(signed_in_session(is_staff=True)), session_authentication(signed_in_session())
        assert first is not None and second is not None
        self.assertEqual((True, False), (first.user.is_staff, second.user.is_staff))

    def test_a_signed_in_user_needs_an_integer_id(self) -> None:
        with self.assertRaises(TypeError):
            RequestUser(id="7", username="ops")  # type: ignore[arg-type]

    def test_a_session_signs_in_only_an_active_user(self) -> None:
        self.assertIs(ANONYMOUS_USER, user_from_session(SessionData()))
        self.assertIs(ANONYMOUS_USER, user_from_session(SessionData(user_id=3, is_active=False, is_staff=True)))
        self.assertIs(ANONYMOUS_USER, user_from_session({"user_id": 3}))

        user = user_from_session(SessionData(user_id=3, username="alice", display_name="", is_active=True, is_staff=True))
        self.assertEqual(RequestUser(id=3, username="alice", display_name="alice", is_staff=True), user)

    def test_a_projects_session_model_may_ask_for_more_before_it_signs_anyone_in(self) -> None:
        class TwoFactorSession(SessionData):
            code_checked: bool = False

            def is_authenticated(self) -> bool:
                return super().is_authenticated() and self.code_checked

        for checked in (False, True):
            session = TwoFactorSession(user_id=3, username="alice", is_active=True, code_checked=checked)
            self.assertEqual(checked, user_from_session(session).is_authenticated)
            self.assertEqual(checked, session_authentication(session) is not None)

    def test_a_session_model_that_counts_guests_in_still_names_no_user(self) -> None:
        class GuestSession(SessionData):
            guest: bool = False

            def is_authenticated(self) -> bool:
                return self.guest or super().is_authenticated()

        self.assertIs(ANONYMOUS_USER, user_from_session(GuestSession(guest=True)))
        self.assertEqual(3, user_from_session(GuestSession(guest=True, user_id=3, is_active=True)).id)

    def test_without_a_pipeline_the_session_answers(self) -> None:
        """Bare server applications and hand-built test requests keep their old behavior."""
        bare = SimpleNamespace(ctx=SimpleNamespace(session=signed_in_session()))
        self.assertEqual(3, request_user(bare).id)
        self.assertIs(ANONYMOUS_USER, request_user(SimpleNamespace(ctx=SimpleNamespace())))


class ResolveAuthenticatorsTest(unittest.TestCase):
    def test_unset_means_the_session_when_sessions_are_on_and_nothing_otherwise(self) -> None:
        (only,) = resolve_authenticators(None, session_enabled=True)
        self.assertIsInstance(only, SessionAuthentication)
        self.assertEqual((), resolve_authenticators(None, session_enabled=False))

    def test_a_project_method_is_named_by_import_path(self) -> None:
        (method,) = resolve_authenticators([f"{__name__}.NeverAuthentication"], session_enabled=False)
        self.assertIsInstance(method, NeverAuthentication)

    def test_configuration_mistakes_are_refused_at_startup(self) -> None:
        cases = (
            (["session"], False, "web.session.enabled"),
            (["session", "session"], True, "twice"),
            (["sesion"], True, "unknown 'sesion'"),
        )
        for names, session_enabled, message in cases:
            with self.subTest(names=names), self.assertRaisesRegex(ValueError, message):
                resolve_authenticators(names, session_enabled=session_enabled)
        with self.assertRaisesRegex(TypeError, "authenticate"):
            resolve_authenticators([f"{__name__}.signed_in_session"], session_enabled=False)


class PipelineTest(unittest.TestCase):
    def test_the_first_method_to_recognize_a_credential_decides(self) -> None:
        other = RequestUser(id=99, username="other")
        app = OldmanServer("authentication_pipeline_order")
        try:
            install_authentication(app, (NeverAuthentication(), HeaderAuthentication(), HeaderAuthentication(user=other)), session_enabled=False)

            @app.get("/who")
            async def who(request):
                auth = await authenticate_request(request)
                self.assertIs(auth, request.ctx.auth)
                return json({"id": request.ctx.user.id, "method": auth.method if auth else None})

            _, recognized = app.test_client.get("/who", headers={"x-test-user": "1"})
            _, anonymous = app.test_client.get("/who")
        finally:
            OldmanServer.unregister_app(app)

        self.assertEqual({"id": 7, "method": "header"}, recognized.json)
        self.assertEqual({"id": None, "method": None}, anonymous.json)

    def test_without_a_method_no_request_is_examined(self) -> None:
        """A service with no session and no method listed has nobody to recognize, and pays nothing for it."""
        app = OldmanServer("authentication_pipeline_none")
        try:
            install_authentication(app, (), session_enabled=False)
            self.assertFalse(app.request_middleware)  # before the test client adds its own

            @app.get("/who")
            async def who(request):
                return json({"recorded": sorted(vars(request.ctx)), "signed_in": request_user(request).is_authenticated})

            _, response = app.test_client.get("/who")
        finally:
            OldmanServer.unregister_app(app)

        self.assertEqual({"recorded": [], "signed_in": False}, response.json)

    def test_an_endpoint_that_does_not_ask_costs_the_request_nothing(self) -> None:
        """Without sessions a public endpoint runs no method, and there is no user to read, not an anonymous one."""
        app = OldmanServer("authentication_public_endpoint")
        method = CountingAuthentication()
        install_authentication(app, (method,), session_enabled=False)
        self.assertFalse(app.request_middleware)

        @app.get("/public")
        async def public(request):
            with self.assertRaises(AttributeError):
                request.ctx.user  # noqa: B018
            with self.assertRaisesRegex(RuntimeError, "authenticate_request"):
                request_user(request)
            return json(sorted(vars(request.ctx)))

        (response,) = serve(self, app, {"url": "/public", "headers": {"x-test-user": "1"}})
        self.assertEqual((200, [], 0), (response.status, response.json, method.asked))

    def test_everybody_asking_about_one_request_gets_one_answer(self) -> None:
        """A project's method may use its credential up, so it is asked once however many checks a request passes."""
        from oldman.web.auth import authenticated_by, login_required, staff_required
        from oldman.web.http import HTTPMethodView
        from oldman.web.security.csrf import StatelessCSRFManager, csrf_protect

        app = OldmanServer("authentication_asked_once")
        method = CountingAuthentication()
        install_authentication(app, (method,), session_enabled=False)
        app.ctx.csrf = StatelessCSRFManager()
        app.ctx.csrf.register_enforcement(app)

        class View(HTTPMethodView):
            require_authenticated = True

            @csrf_protect()
            @authenticated_by("header")
            @staff_required()
            @login_required(user_keyword="user_id")
            async def post(self, request, user_id: int):
                await authenticate_request(request)
                return json({"id": user_id})

        app.add_route(View.as_view(), "/view")
        response, refused = serve(self, app, {"method": "post", "url": "/view", "headers": {"x-test-user": "1"}}, {"method": "post", "url": "/view"})
        self.assertEqual((200, {"id": 7}), (response.status, response.json))
        self.assertEqual((403, 2), (refused.status, method.asked))

    def test_a_refused_request_is_left_untouched(self) -> None:
        from oldman.web.auth import api_login_required, authenticated_by

        class PlainHeaderAuthentication:
            name = "header"

            def authenticate(self, request):
                return Authentication("header", STAFF) if request.headers.get("x-test-user") else None

        for number, method in enumerate((HeaderAuthentication(), PlainHeaderAuthentication())):
            with self.subTest(method=type(method).__name__):
                app = OldmanServer(f"authentication_refused_{number}")
                install_authentication(app, (method,), session_enabled=False)
                recorded: list[list[str] | None] = []

                @app.get("/callers")
                @authenticated_by("header")
                async def callers(request):
                    return json({"user": request.ctx.user.id})

                @app.get("/mine")
                @api_login_required
                async def mine(request):
                    return json({"user": request.ctx.user.id})

                @app.on_response
                async def note(request, response, recorded=recorded):
                    del response
                    context = existing_context(request)
                    recorded.append(None if context is None else sorted(vars(context)))

                for url in ("/callers", "/mine"):
                    recorded.clear()
                    with patch.dict(conf.__dict__, {"settings": DefaultSettings()}):
                        admitted, refused = serve(self, app, {"url": url, "headers": {"x-test-user": "1"}}, {"url": url})
                    self.assertEqual((200, 401, "application/json"), (admitted.status, refused.status, refused.content_type))
                    self.assertEqual([["auth", "user"], None], recorded)

    def test_a_user_is_refused_in_the_language_of_their_request(self) -> None:
        from pathlib import Path

        from babel.support import Translations

        from oldman.i18n import bind_translations, reset_translations
        from oldman.web.auth import login_required

        app = OldmanServer("authentication_refused_language")
        install_authentication(app, (HeaderAuthentication(),), session_enabled=False)
        locales = Path(__file__).resolve().parents[1] / "oldman/locales"
        catalogs = {language: Translations.load(str(locales), [language]) for language in ("en", "zh_Hans")}

        @app.get("/callers/<language:str>")
        async def callers(request, language: str):
            bound = bind_translations(catalogs[language])
            try:
                return await refused(request)
            finally:
                reset_translations(bound)

        @login_required(response_mode="json")
        async def refused(request):
            raise AssertionError(request)

        with patch.dict(conf.__dict__, {"settings": DefaultSettings()}):
            answers = serve(self, app, *({"url": f"/callers/{language}"} for language in ("en", "zh_Hans", "en")))
        self.assertEqual(["Authentication required", "需要登录", "Authentication required"], [answer.json["message"] for answer in answers])

    def test_the_methods_behind_one_that_waits_are_still_tried_in_order(self) -> None:
        class PlainAuthentication(HeaderAuthentication):
            name = "plain"

            def authenticate(self, request: Any) -> Any:  # pyrefly: ignore[bad-override]
                return Authentication(method="plain", user=self.user) if request.headers.get(self.header) else None

        app = OldmanServer("authentication_waiting_order")
        install_authentication(
            app, (NeverAuthentication(), PlainAuthentication(header="x-plain"), NeverAuthentication(), HeaderAuthentication()), session_enabled=False
        )

        @app.get("/who")
        async def who(request):
            auth = await authenticate_request(request)
            return json(auth.method if auth else None)

        found = serve(
            self,
            app,
            {"url": "/who", "headers": {"x-plain": "1", "x-test-user": "1"}},
            {"url": "/who", "headers": {"x-test-user": "1"}},
            {"url": "/who"},
        )
        self.assertEqual(["plain", "header", None], [response.json for response in found])


class SessionUserTest(unittest.TestCase):
    """With sessions on, every request carries its session's user; the other methods still wait to be asked."""

    def who(
        self, methods: tuple[Any, ...], *, session: SessionData, path: str, headers: dict[str, str] | None = None
    ) -> tuple[int | None, str | None]:
        app = OldmanServer(f"session_user_{self.id().rpartition('.')[2]}")
        try:
            with_session(app, lambda: session)
            install_authentication(app, methods, session_enabled=True)

            async def reads(request):
                auth = request.ctx.auth
                return json([request.ctx.user.id, auth.method if auth else None])

            async def asks(request):
                await authenticate_request(request)
                return await reads(request)

            async def asks_after_a_look(request):
                await reads(request)
                return await asks(request)

            app.add_route(reads, "/reads")
            app.add_route(asks, "/asks")
            app.add_route(asks_after_a_look, "/looks-then-asks")
            _, response = app.test_client.get(path, headers=headers or {})
        finally:
            OldmanServer.unregister_app(app)
        self.assertEqual(200, response.status, response.text)
        return tuple(response.json)

    def test_a_public_page_knows_its_visitor(self) -> None:
        methods = (SessionAuthentication(),)
        for path in ("/reads", "/asks"):
            self.assertEqual((3, "session"), self.who(methods, session=signed_in_session(), path=path))
            self.assertEqual((None, None), self.who(methods, session=SessionData(), path=path))

    def test_a_projects_own_session_method_decides_whether_the_session_counts(self) -> None:
        class AtHome(SessionAuthentication):
            def authenticate(self, request: Any) -> Any:
                return super().authenticate(request) if request.headers.get("x-address") == "home" else None

        class AtHomeLater(SessionAuthentication):
            async def authenticate(self, request: Any) -> Any:  # type: ignore[override]
                return super().authenticate(request) if request.headers.get("x-address") == "home" else None

        for method in (AtHome(), AtHomeLater()):
            for methods in ((method,), (method, NeverAuthentication()), (NeverAuthentication(), method)):
                for path in ("/reads", "/asks"):
                    with self.subTest(method=type(method).__name__, methods=len(methods), first=methods[0] is method, path=path):
                        self.assertEqual((None, None), self.who(methods, session=signed_in_session(), path=path))
                        self.assertEqual((3, "session"), self.who(methods, session=signed_in_session(), path=path, headers={"x-address": "home"}))

    def test_another_credential_counts_from_the_moment_somebody_asks(self) -> None:
        methods = (SessionAuthentication(), HeaderAuthentication())
        token = {"x-test-user": "1"}
        self.assertEqual((None, None), self.who(methods, session=SessionData(), path="/reads", headers=token))
        for path in ("/asks", "/looks-then-asks"):  # a look at the visitor's session is not an answer
            self.assertEqual((7, "header"), self.who(methods, session=SessionData(), path=path, headers=token))
            self.assertEqual((3, "session"), self.who(methods, session=signed_in_session(), path=path, headers=token))

    def test_the_order_of_the_methods_decides_between_two_credentials(self) -> None:
        methods = (HeaderAuthentication(), SessionAuthentication())
        token = {"x-test-user": "1"}
        self.assertEqual((7, "header"), self.who(methods, session=signed_in_session(), path="/asks", headers=token))
        self.assertEqual((3, "session"), self.who(methods, session=signed_in_session(), path="/asks"))

    def test_a_service_that_does_not_list_the_session_signs_nobody_in_by_it(self) -> None:
        methods = (HeaderAuthentication(),)
        for path in ("/reads", "/asks"):
            self.assertEqual((None, None), self.who(methods, session=signed_in_session(), path=path))


class DecoratedViewTest(unittest.TestCase):
    """What a decorator returns stays a coroutine function, also when it turns the request away."""

    def setUp(self) -> None:
        self.enterContext(patch.dict(conf.__dict__, {"settings": DefaultSettings()}))

    def test_a_refusal_can_be_awaited_like_any_answer(self) -> None:
        from oldman.web.auth import api_login_required, authenticated_by, staff_required

        async def view(request):
            return text("in")

        def plain_view(request):
            return text("in")

        decorators: tuple[Any, ...] = (api_login_required, authenticated_by("header"), staff_required(response_mode="json"))
        for decorator in decorators:
            for handler in (view, plain_view):
                decorated = decorator(handler)
                self.assertTrue(inspect.iscoroutinefunction(decorated))
                self.assertEqual(handler.__name__, decorated.__name__)
                anonymous = decorator_request(session=SessionData())
                self.assertEqual(401, run_async(decorated(anonymous)).status)
                self.assertEqual(b"in", run_async(decorated(authenticated_by_header(decorator_request()))).body)

    def test_a_request_built_by_hand_is_who_its_context_says(self) -> None:
        """A project's unit test puts the user on ``ctx`` and calls the view; no method is asked, and headers are not needed."""
        from oldman.web import HTTPMethodView
        from oldman.web.auth import authenticated_by, login_required, staff_required

        @staff_required(response_mode="json")
        async def staff_page(request):
            return request.ctx.user.id

        @login_required(response_mode="json", user_keyword="user_id")
        async def own_page(request, user_id: int):
            return user_id

        @authenticated_by("header")
        async def callers(request):
            return request.ctx.auth.method

        class View(HTTPMethodView):
            require_authenticated = True
            response_mode = "json"

            async def get(self, request):
                return self.is_authenticated(request)

        configured = OldmanServer("authentication_by_hand")
        install_authentication(configured, (UnaskedAuthentication(),), session_enabled=False)
        applications = {"no application": {}, "configured": {"app": configured}, "bare": {"app": OldmanServer("authentication_by_hand_bare")}}
        for name, more in applications.items():

            def built(more=more, **ctx: Any) -> Any:
                return SimpleNamespace(method="GET", path="/", args={}, query_string="", ctx=SimpleNamespace(**ctx), **more)

            async def status(answer: Any) -> Any:
                found = await answer
                return getattr(found, "status", found)

            with self.subTest(application=name):
                self.assertEqual(7, asyncio.run(status(staff_page(built(user=STAFF)))))
                self.assertEqual(7, asyncio.run(status(own_page(built(user=STAFF)))))  # type: ignore[call-arg]
                self.assertIs(True, asyncio.run(status(View.as_view()(built(user=STAFF)))))
                self.assertEqual("header", asyncio.run(status(callers(built(user=STAFF, auth=Authentication("header", STAFF))))))
                self.assertEqual(401, asyncio.run(status(staff_page(built(user=ANONYMOUS_USER)))))
                self.assertEqual(401, asyncio.run(status(View.as_view()(built()))))

    def test_the_request_may_be_passed_by_name(self) -> None:
        from oldman.web.auth import login_required

        @login_required(response_mode="json")
        async def page(request):
            return request.ctx.user.id

        class View:
            @login_required(response_mode="json")
            async def get(self, request):
                return request.ctx.user.id

        request = SimpleNamespace(ctx=SimpleNamespace(user=STAFF), headers={}, args={})
        self.assertEqual((7, 7), (run_async(page(request=request)), run_async(View().get(request=request))))

    def test_the_headers_are_looked_up_and_never_copied(self) -> None:
        from oldman.web.auth import api_login_required, login_required
        from oldman.web.http import resolve_response_mode
        from oldman.web.request import bearer_credential, request_accepts_json, request_sends_json

        async def view(request):
            return text("in")

        for decorator in (api_login_required(), login_required()):
            request = decorator_request(session=SessionData())
            request.headers = CountedHeaders(accept="application/json")
            self.assertEqual(401, run_async(decorator(view)(request)).status)
        request: Any = SimpleNamespace(headers=CountedHeaders({"accept": "application/json", "authorization": "bearer  a b "}), args={})
        self.assertEqual(
            ("json", "a b", True, False),
            (resolve_response_mode(request), bearer_credential(request), request_accepts_json(request), request_sends_json(request)),
        )


class UserWrittenByTheProjectTest(unittest.TestCase):
    """A project may put a user on the request itself; every check goes by what is written there."""

    OTHER = RequestUser(id=42, username="customer")

    class Orders(PermissionSet, namespace="written_orders"):
        view = Permission("View orders")

    def setUp(self) -> None:
        self.enterContext(patch.dict(conf.__dict__, {"settings": DefaultSettings()}))

    def answers(self, methods: tuple[Any, ...], middleware: Any, *, session_enabled: bool = True) -> dict[str, Any]:
        """Each kind of check, asked by somebody whose session and whose header both name a superuser."""
        from oldman.web.auth import has_perm, login_required, staff_required
        from oldman.web.http import HTTPMethodView

        self.number = getattr(self, "number", 0) + 1
        app = OldmanServer(f"authentication_written_{self.number}")
        if session_enabled:
            with_session(app, lambda: signed_in_session(is_staff=True, is_superuser=True))

        install_authentication(app, methods, session_enabled=session_enabled)
        app.register_middleware(middleware, "request")

        @app.get("/login")
        @login_required(response_mode="json", user_keyword="user_id")
        async def login(request, user_id: int):
            return json([user_id, request.ctx.user.id])

        @app.get("/staff")
        @staff_required(response_mode="json")
        async def staff(request):
            return json("in")

        @app.get("/perm")
        async def perm(request):
            return json(await has_perm(request, self.Orders.view))

        class View(HTTPMethodView):
            require_authenticated = True
            response_mode = "json"

            async def get(self, request):
                return json(request.ctx.user.id)

        app.add_route(View.as_view(), "/view")
        answers = serve(self, app, *({"url": f"/{name}", "headers": {"x-test-user": "1"}} for name in ("login", "staff", "perm", "view")))
        return {
            name: answer.json if answer.status == 200 else answer.status
            for name, answer in zip(("login", "staff", "perm", "view"), answers, strict=True)
        }

    COMBINATIONS = {
        "session": ((SessionAuthentication(),), True),
        "session, header": ((SessionAuthentication(), HeaderAuthentication(ROOT)), True),
        "header, session": ((HeaderAuthentication(ROOT), SessionAuthentication()), True),
        "header beside a session it does not list": ((HeaderAuthentication(ROOT),), True),
        "header": ((HeaderAuthentication(ROOT),), False),
    }

    def test_without_such_a_middleware_everybody_is_let_in(self) -> None:
        for name, (methods, session_enabled) in self.COMBINATIONS.items():
            with self.subTest(methods=name):
                found = self.answers(methods, lambda request: None, session_enabled=session_enabled)
                self.assertEqual(("in", True), (found["staff"], found["perm"]))
                self.assertEqual([found["view"]] * 2, found["login"])

    def test_a_middleware_that_makes_the_caller_anonymous_is_obeyed(self) -> None:
        def suspend(request):
            request.ctx.user = ANONYMOUS_USER

        for name, (methods, session_enabled) in self.COMBINATIONS.items():
            with self.subTest(methods=name):
                self.assertEqual(
                    {"login": 401, "staff": 401, "perm": False, "view": 401}, self.answers(methods, suspend, session_enabled=session_enabled)
                )

    def test_a_middleware_that_answers_for_another_user_is_obeyed(self) -> None:
        def impersonate(request):
            request.ctx.user = self.OTHER

        for name, (methods, session_enabled) in self.COMBINATIONS.items():
            with self.subTest(methods=name):
                self.assertEqual(
                    {"login": [42, 42], "staff": 403, "perm": False, "view": 42}, self.answers(methods, impersonate, session_enabled=session_enabled)
                )

    def test_a_project_object_on_the_request_leaves_the_decision_to_the_methods(self) -> None:
        """A database row for the views has no ``is_authenticated``; who is calling is still what the methods said."""

        async def load_row(request):
            if await authenticate_request(request) is not None:
                request.ctx.user = SimpleNamespace(id=7, email="root@example.com")

        for name, (methods, session_enabled) in self.COMBINATIONS.items():
            with self.subTest(methods=name):
                expected = self.answers(methods, lambda request: None, session_enabled=session_enabled)
                expected["login"] = [expected["login"][0], 7]  # what the view itself reads is the row
                expected["view"] = 7
                self.assertEqual(expected, self.answers(methods, load_row, session_enabled=session_enabled))

    def test_a_middleware_may_refuse_what_the_methods_recognized(self) -> None:
        async def refuse(request):
            self.assertIsNotNone(await authenticate_request(request))
            record_authentication(request, None)

        for name, (methods, session_enabled) in self.COMBINATIONS.items():
            with self.subTest(methods=name):
                self.assertEqual(
                    {"login": 401, "staff": 401, "perm": False, "view": 401}, self.answers(methods, refuse, session_enabled=session_enabled)
                )


class EveryPageAsksWhoIsCallingTest(unittest.TestCase):
    """The framework's own pages and checks know a caller who sends no session, only another credential."""

    class Pages(PermissionSet, namespace="asking_pages"):
        view = Permission("View pages")

    def setUp(self) -> None:
        from tests.test_oldman_admin_runtime import runtime_settings

        self.enterContext(patch.dict(conf.__dict__, {"settings": runtime_settings()}))
        self.app = OldmanServer(f"asking_{self.id().rpartition('.')[2]}")
        self.addCleanup(OldmanServer.unregister_app, self.app)

        with_session(self.app, SessionData)
        install_authentication(self.app, (SessionAuthentication(), HeaderAuthentication(ROOT)), session_enabled=True)

    def statuses(self, method: str, path: str) -> tuple[int, int]:
        """The answers to nobody, and to a caller recognized by a header."""
        ask = getattr(self.app.test_client, method)
        return tuple(ask(path, headers=headers, follow_redirects=False)[1].status for headers in ({}, {"x-test-user": "1"}))

    def test_permission_checks(self) -> None:
        from oldman.web.auth import has_perm, permissions_not_held
        from oldman.web.http import access_denied_response

        @self.app.get("/perm")
        async def perm(request):
            return text("", 200 if await has_perm(request, self.Pages.view) else 403)

        @self.app.get("/not-held")
        async def not_held(request):
            return text("", 403 if await permissions_not_held(request, ["asking_pages.view"]) else 200)

        @self.app.get("/denied")
        async def denied(request):
            return await access_denied_response(request, response_mode="json")

        self.assertEqual((403, 200), self.statuses("get", "/perm"))
        self.assertEqual((403, 200), self.statuses("get", "/not-held"))
        self.assertEqual((401, 403), self.statuses("get", "/denied"))

    def test_csrf_protection_leaves_a_header_credential_alone(self) -> None:
        from oldman.web.security.csrf import StatelessCSRFManager, csrf_protect

        manager = StatelessCSRFManager(self.app)

        @self.app.post("/protected")
        @csrf_protect()
        async def protected(request):
            return text("")

        self.assertEqual((403, 200), self.statuses("post", "/protected"))
        manager.register_enforcement(self.app)

        @self.app.post("/everywhere")
        async def everywhere(request):
            return text("")

        self.assertEqual((403, 200), self.statuses("post", "/everywhere"))

    def test_login_reset_and_account_pages(self) -> None:
        from oldman.auth import AuthSettings
        from oldman.web.auth import AccountFlow, LoginFlow, PasswordResetFlow
        from oldman.web.security.csrf import StatelessCSRFManager

        async def render(request, page, /, **context):
            return text(page)

        StatelessCSRFManager(self.app)
        settings: dict[str, Any] = {"auth_settings": AuthSettings(), "login_path": "/signin"}
        LoginFlow(logout_path="/signout", home_path="/home", **settings).register_routes(self.app, render=render)
        PasswordResetFlow(base_path="/reset", home_path="/home", **settings).register_routes(self.app, render=render)
        AccountFlow(profile_path="/me", logout_path="/signout", language_path="/language", **settings).register_routes(self.app, render=render)

        self.assertEqual((200, 302), self.statuses("get", "/signin"))
        self.assertEqual((403, 302), self.statuses("post", "/signin"))
        self.assertEqual((200, 302), self.statuses("get", "/reset"))
        # The page is about the browser's session: a caller without one is known, not sent to the login page, and refused.
        self.assertEqual((302, 401), self.statuses("get", "/me"))

    def test_a_caller_a_middleware_turned_away_gets_the_login_page_and_not_a_circle(self) -> None:
        """The page sends them to the login page, which must not send them back because their session is still valid."""
        from oldman.auth import AuthSettings
        from oldman.web.auth import LoginFlow, PasswordResetFlow, login_required
        from oldman.web.security.csrf import StatelessCSRFManager

        @self.app.on_request
        async def suspend(request):
            request.ctx.session = signed_in_session()
            await authenticate_request(request)
            record_authentication(request, None)

        @self.app.get("/home")
        @login_required(login_url="/signin", response_mode="html")
        async def home(request):
            return text("home")

        async def render(request, page, /, **context):
            return text(page)

        StatelessCSRFManager(self.app)
        settings: dict[str, Any] = {"auth_settings": AuthSettings(), "login_path": "/signin", "home_path": "/home"}
        LoginFlow(logout_path="/signout", **settings).register_routes(self.app, render=render)
        PasswordResetFlow(base_path="/reset", **settings).register_routes(self.app, render=render)
        self.assertEqual((302, 302), self.statuses("get", "/home"))
        self.assertEqual((200, 200), self.statuses("get", "/signin"))
        self.assertEqual((200, 200), self.statuses("get", "/reset"))

    def test_the_admin_and_its_models(self) -> None:
        from oldman.apps.admin.site import AdminSite
        from tests.test_oldman_admin_runtime import RuntimeAdminRecord, install_admin

        site = AdminSite("asking_admin")
        admin = site.register(RuntimeAdminRecord)
        install_admin(self.app, db_manager=Mock(), admin_site=site)

        @self.app.get("/may-view")
        async def may_view(request):
            return text("", 200 if await admin.has_view_permission(request) else 403)

        self.assertEqual((403, 200), self.statuses("get", "/may-view"))
        with patch.object(AdminSite, "render", AsyncMock(return_value=text("index"))):
            self.assertEqual((302, 200), self.statuses("get", "/control"))


class PermissionsReadTheRequestUserTest(unittest.TestCase):
    """Every check answers for whatever the pipeline recorded, not only for a session."""

    def setUp(self) -> None:
        # A refusal names the site's login page, read from the settings.
        self.enterContext(patch.dict(conf.__dict__, {"settings": DefaultSettings()}))

    def test_decorators_accept_a_user_from_any_method(self) -> None:
        from oldman.web.auth import login_required, staff_required, superuser_required

        @login_required(response_mode="json", user_keyword="user_id")
        async def mine(request, user_id: int | None = None):
            return text(str(user_id))

        @staff_required(response_mode="json")
        async def staff_only(request):
            return text("staff")

        @superuser_required(response_mode="json")
        async def superuser_only(request):
            return text("superuser")

        request = authenticated_by_header(decorator_request())
        self.assertEqual(b"7", run_async(mine(request)).body)
        self.assertEqual(b"staff", run_async(staff_only(request)).body)
        self.assertEqual(403, run_async(superuser_only(request)).status)

        anonymous = decorator_request(session=SessionData())
        record_authentication(anonymous, None)
        self.assertEqual(401, run_async(mine(anonymous)).status)

    def test_a_projects_own_object_called_session_is_not_the_browser_session(self) -> None:
        """Projects keep their HTTP client on ``app.ctx``, and that is a session too."""
        from oldman.web.auth import login_required

        app = OldmanServer("http_client_called_session")
        app.ctx.session = SimpleNamespace(closed=False)

        @app.get("/mine")
        @login_required(response_mode="json")
        async def mine(request):
            return text("never")

        self.assertEqual(401, serve(self, app, {"url": "/mine"})[0].status)

    def test_http_method_view_gates_read_the_request_user(self) -> None:
        from oldman.web.http import HTTPMethodView

        class StaffView(HTTPMethodView):
            require_authenticated = True

            async def check_permission(self, request, *, method_name: str, route_kwargs: dict[str, object]):
                return request_user(request).is_staff, None

            async def get(self, request):
                return text("ok")

        request = authenticated_by_header(view_request(headers={"accept": "application/json"}))
        self.assertEqual(b"ok", asyncio.run(StaffView().dispatch_request(request)).body)

    def test_admin_permission_and_self_protection_read_the_request_user(self) -> None:
        from oldman.apps.admin.model_admin import request_user_id
        from oldman.apps.admin.permissions import has_admin_permission

        request = authenticated_by_header(decorator_request())
        self.assertTrue(has_admin_permission(request))
        self.assertFalse(has_admin_permission(request, require_superuser=True))
        # Self-protection compares against this id; None would switch it off for token callers.
        self.assertEqual(7, request_user_id(request))

    def test_pages_about_this_browser_session_refuse_other_callers(self) -> None:
        from oldman_server import Unauthorized

        from oldman.web.auth import authenticated_session

        with self.assertRaises(Unauthorized):
            authenticated_session(authenticated_by_header(decorator_request()))
        self.assertEqual(3, authenticated_session(decorator_request(session=signed_in_session())).user_id)
        with self.assertRaisesRegex(RuntimeError, "Session middleware"):
            authenticated_session(decorator_request(session=None))


class CsrfFollowsTheCredentialTest(unittest.TestCase):
    def test_only_a_non_ambient_credential_without_a_signed_in_session_is_exempt(self) -> None:
        header = Authentication(method="header", user=STAFF, ambient=False)
        cookie = Authentication(method="session", user=STAFF, ambient=True)
        cases = (
            (header, SessionData(), True),
            (header, signed_in_session(), False),
            (cookie, signed_in_session(), False),
            (None, SessionData(), False),
        )
        for auth, session, exempt in cases:
            with self.subTest(method=auth and auth.method, session=session.user_id):
                request = SimpleNamespace(ctx=SimpleNamespace(session=session))
                record_authentication(request, auth)
                self.assertIs(exempt, exempt_from_csrf(request))

    def test_enforce_csrf_skips_exempt_requests_and_checks_the_rest(self) -> None:
        from oldman_server import Forbidden

        from oldman.web.exceptions import CSRFFailure
        from oldman.web.security.csrf.decorators import enforce_csrf

        manager = Mock()
        manager.get_token_from_request.return_value = None

        enforce_csrf(manager, authenticated_by_header(decorator_request()))
        manager.get_token_from_request.assert_not_called()

        session_request = decorator_request(session=signed_in_session())
        record_authentication(session_request, Authentication(method="session", user=STAFF))
        with self.assertRaisesRegex(CSRFFailure, "CSRF token missing") as refused:
            enforce_csrf(manager, session_request)
        # Still a Forbidden for handlers; the page tells the visitor to reload instead of "no permission".
        self.assertTrue(issubclass(CSRFFailure, Forbidden))
        self.assertIn("Reload the page and try again.", refused.exception.page_description)


if __name__ == "__main__":
    unittest.main()
