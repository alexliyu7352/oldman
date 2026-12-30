"""A credential the server knows, a fixed one or a token checked before, needs no Python; every answer stays the one the full check gives."""

from __future__ import annotations

import asyncio
import time
import unittest
from collections.abc import Callable
from functools import wraps
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from oldman_server import OldmanServer
from oldman_server.config import Config
from oldman_server.native import native_server
from oldman_server.response import json
from oldman_server.testing.reusable import ReusableClient
from oldman_server.views import HTTPMethodView as ServerMethodView

import oldman.conf as conf
from oldman.conf.schemas import AuthConfig, DefaultSettings
from oldman.web.auth import api_login_required, authenticated_by, decorators, login_required, staff_required, superuser_required
from oldman.web.authentication import (
    APIKeyAuthentication,
    Authentication,
    HTTPBasicAuthentication,
    JWTAuthentication,
    install_authentication,
    issue_access_token,
    record_authentication,
    resolve_authenticators,
    revoke_access_token,
    revoke_user_tokens,
)
from oldman.web.authentication.jwt import _revocation_keys
from oldman.web.http import HTTPMethodView
from oldman.web.session import DefaultSessionInterface, Session
from tests.test_oldman_web_authentication import HeaderAuthentication, signed_in_session, with_session
from tests.test_oldman_web_http_basic_authentication import basic
from tests.test_oldman_web_jwt_authentication import MemoryRedis, a_user

NATIVE = native_server(Config())
MONITOR, WORKER, FOREIGN = "monitor-0123456789", "worker-9876543210", "钥匙-0123456789"
KEYS: dict[str, Any] = {"monitor": {"secret": MONITOR}, "worker": {"secret": WORKER}, "foreign": {"secret": FOREIGN}}

#: What programs send, right, wrong and in every odd shape: the same for each list of methods.
REQUESTS: dict[str, dict[str, Any]] = {
    "nothing": {},
    "a cookie nobody asked about": {"headers": {"cookie": "theme=dark"}},
    "another header": {"headers": {"x-api-keys": MONITOR}},
    "the first key": {"headers": {"x-api-key": MONITOR}},
    "the second key": {"headers": {"X-Api-Key": WORKER}},
    "a key that is not ASCII": {"headers": {"x-api-key": FOREIGN.encode()}},
    "a wrong key that is not ASCII": {"headers": {"x-api-key": "钥匙".encode()}},
    "a wrong key": {"headers": {"x-api-key": "nobody"}},
    "an empty key": {"headers": {"x-api-key": ""}},
    "one character less": {"headers": {"x-api-key": MONITOR[:-1]}},
    "one character more": {"headers": {"x-api-key": f"{MONITOR}0"}},
    "another case": {"headers": {"x-api-key": MONITOR.upper()}},
    "the right key twice": {"headers": [("x-api-key", MONITOR), ("x-api-key", MONITOR)]},
    "a right key, then a wrong one": {"headers": [("x-api-key", MONITOR), ("x-api-key", "nobody")]},
    "a wrong key, then a right one": {"headers": [("x-api-key", "nobody"), ("x-api-key", MONITOR)]},
    "Basic": {"headers": basic("ops", "s3cret:x")},
    "Basic with a password that is not ASCII": {"headers": basic("admin", "密码")},
    "Basic in lower case": {"headers": basic("ops", "s3cret:x", scheme="basic")},
    "Basic with a wrong password": {"headers": basic("ops", "s3cret")},
    "Bearer with a key": {"headers": {"authorization": f"Bearer {WORKER}"}},
    "Bearer with something else": {"headers": {"authorization": "Bearer a.b.c"}},
    "a key and Basic": {"headers": {"x-api-key": MONITOR, **basic("ops", "s3cret:x")}},
    "a wrong key and Basic": {"headers": {"x-api-key": "nobody", **basic("ops", "s3cret:x")}},
    "a key in the address": {"params": {"key": MONITOR}},
    "a key in the address and Basic": {"params": {"key": MONITOR}, "headers": basic("ops", "s3cret:x")},
    "a stored session": {"headers": {"cookie": "sid=alice"}},
    "a stored session and a key": {"headers": {"cookie": "sid=alice", "x-api-key": MONITOR}},
    "a stored session a middleware read": {"headers": {"cookie": "sid=alice", "x-written": "session"}},
    "a stored session a middleware read, and a key": {"headers": {"cookie": "sid=alice", "x-written": "session", "x-api-key": MONITOR}},
    "a session that has ended, and a key": {"headers": {"cookie": "sid=gone", "x-api-key": MONITOR}},
    "the project's own method": {"headers": {"x-test-user": "1"}},
    "the project's own method and a key": {"headers": {"x-test-user": "1", "x-api-key": MONITOR}},
    "a user a middleware wrote and a key": {"headers": {"x-written": "user", "x-api-key": MONITOR}},
    "a caller a middleware wrote": {"headers": {"x-written": "caller"}},
    "nobody, says a middleware, and a key": {"headers": {"x-written": "auth", "x-api-key": MONITOR}},
    "a key a middleware took away": {"headers": {"x-written": "headers", "x-api-key": MONITOR}},
}


class OurKeys(APIKeyAuthentication):
    """A project's own way of reading keys, built on the framework's."""

    def authenticate(self, request: Any) -> Any:
        return super().authenticate(request) if request.headers.get("x-test-user") else None


def keys_but_one() -> APIKeyAuthentication:
    """The framework's own class, with another check put on the instance."""
    method = APIKeyAuthentication()
    recognized = method.authenticate

    def authenticate(request: Any) -> Any:
        found = recognized(request)
        return None if found is not None and found.caller == "monitor" else found

    method.authenticate = authenticate  # type: ignore[method-assign]
    return method


class StoredSessions(DefaultSessionInterface):
    """The framework's sessions, read from a dict instead of Redis."""

    async def _get_redis(self) -> Any:
        store: Any = MemoryRedis()
        store.values[self._get_session_key("alice")] = signed_in_session().to_msgpack()
        return store


#: Name: the methods, the settings of the keys, whether the service has sessions, and whether the server can answer some requests by itself.
LISTS: dict[str, tuple[Any, dict[str, Any], bool, bool]] = {
    "keys": (lambda: (APIKeyAuthentication(),), KEYS, False, True),
    "keys, then Basic": (lambda: (APIKeyAuthentication(), HTTPBasicAuthentication()), KEYS, False, True),
    "Basic, then keys": (lambda: (HTTPBasicAuthentication(), APIKeyAuthentication()), KEYS, False, True),
    "sessions, then keys": (lambda: resolve_authenticators(("session", "api_key"), session_enabled=True), KEYS, True, True),
    "keys beside sessions": (lambda: (APIKeyAuthentication(),), KEYS, True, True),
    "tokens": (lambda: resolve_authenticators(("jwt",), session_enabled=False), KEYS, False, True),
    "tokens, then keys": (lambda: resolve_authenticators(("jwt", "api_key"), session_enabled=False), KEYS, False, True),
    "sessions, then tokens": (lambda: resolve_authenticators(("session", "jwt"), session_enabled=True), KEYS, True, True),
    "tokens, then the project's own method": (lambda: (JWTAuthentication(), HeaderAuthentication()), KEYS, False, True),
    "the project's own method, then tokens": (lambda: (HeaderAuthentication(), JWTAuthentication()), KEYS, False, False),
    "a key as Bearer, the project's own method, then tokens": (
        lambda: (APIKeyAuthentication(), HeaderAuthentication(), JWTAuthentication()),
        KEYS | {"worker": {"secret": WORKER, "authorization": True}},
        False,
        True,
    ),
    "keys, then addresses": (lambda: resolve_authenticators(("api_key", "ip_allowlist"), session_enabled=False), KEYS, False, True),
    "a key as Bearer": (lambda: (APIKeyAuthentication(),), KEYS | {"worker": {"secret": WORKER, "authorization": True}}, False, True),
    "a key in the address": (
        lambda: (APIKeyAuthentication(), HTTPBasicAuthentication()),
        KEYS | {"monitor": {"secret": MONITOR, "query_param": "key"}},
        False,
        False,
    ),
    "the project's own method last": (lambda: (APIKeyAuthentication(), HeaderAuthentication()), KEYS, False, True),
    "the project's own method first": (lambda: (HeaderAuthentication(), APIKeyAuthentication()), KEYS, False, False),
    "the project's own way of reading keys": (lambda: (OurKeys(),), KEYS, False, False),
    "another check on the framework's own class": (lambda: (keys_but_one(),), KEYS, False, False),
}


def auth_settings(keys: dict[str, Any]) -> DefaultSettings:
    settings = DefaultSettings()
    settings.web.auth = AuthConfig.model_validate(
        {
            "api_keys": keys,
            "http_basic": {"accounts": {"ops": "s3cret:x", "admin": "密码"}},
            "ip_allowlist": {"here": ["127.0.0.0/8"]},
            "jwt": {"secret": "s" * 48},
        }
    )
    return settings


async def _who(request: Any, **given: Any) -> Any:
    auth, user = request.ctx.auth, request.ctx.user
    return json({"method": auth.method, "caller": auth.caller, "user": user.id, "written": sorted(vars(request.ctx)), "given": given})


def token_requests() -> dict[str, dict[str, Any]]:
    """What a client with an access token sends, in an order that has the server remember it on the way."""
    staff = {"authorization": f"Bearer {issue_access_token(a_user()).token}"}
    member = {"authorization": f"Bearer {issue_access_token(a_user(id=8, is_staff=False)).token}"}
    return {
        "a token": {"headers": staff},
        "a token once more": {"headers": staff},
        "a token the server may know by now": {"headers": staff},
        "the token of a member": {"headers": member},
        "the token of a member once more": {"headers": member},
        "the token of a member the server may know by now": {"headers": member},
        "that token and a key": {"headers": staff | {"x-api-key": MONITOR}},
        "that token and a stored session": {"headers": staff | {"cookie": "sid=alice"}},
        "that token and the project's own method": {"headers": staff | {"x-test-user": "1"}},
        "that token twice": {"headers": [*staff.items(), *staff.items()]},
        "that token, a user a middleware wrote": {"headers": staff | {"x-written": "user"}},
        "that token, nobody, says a middleware": {"headers": staff | {"x-written": "auth"}},
        "that token with another scheme": {"headers": {"authorization": staff["authorization"].replace("Bearer", "Token")}},
        "that token cut short": {"headers": {"authorization": staff["authorization"][:-1]}},
    }


def around(handler: Any) -> Any:
    """A decorator of the project's that waits for the view inside it."""

    @wraps(handler)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        response = await handler(*args, **kwargs)
        response.headers["x-around"] = "1"
        return response

    return wrapper


class KnownCredentialsBase(unittest.TestCase):
    """A service with one endpoint for each kind of guard, and which requests its checks saw."""

    def setUp(self) -> None:
        self.number = 0
        self.loop = asyncio.new_event_loop()
        self.addCleanup(self.loop.close)
        self.checked: list[str] = []
        recognize = decorators.recognize

        def counted(request: Any) -> Any:
            self.checked.append(request.path)
            return recognize(request)

        self.enterContext(patch.object(decorators, "recognize", counted))
        self.enterContext(patch("oldman.web.security.store.security_redis_connection", AsyncMock(return_value=MemoryRedis())))

    def app(self, methods: Any, *, session_enabled: bool = False, stored_sessions: bool = True) -> OldmanServer:
        """A service with these methods and one endpoint for each kind of guard."""
        self.number += 1
        app = OldmanServer(f"known_credentials_{self._testMethodName}_{self.number}")
        self.addCleanup(OldmanServer.unregister_app, app)
        if session_enabled and stored_sessions:
            Session(app, StoredSessions(cookie_name="sid"))

        @app.on_request
        async def middleware(request: Any) -> None:
            match request.headers.get("x-written"):
                case "session" if session_enabled:
                    self.assertIsNotNone(request.ctx.session)
                case "user":
                    request.ctx.user = signed_in_session()
                case "caller":
                    record_authentication(request, Authentication(method="api_key", caller="worker", ambient=False))
                case "auth":
                    request.ctx.auth = None
                case "headers":
                    del request.headers["x-api-key"]

        install_authentication(app, methods, session_enabled=session_enabled)

        class View(HTTPMethodView):
            @authenticated_by("api_key")
            async def get(self, request: Any, name: str) -> Any:
                return await _who(request)

            @login_required(response_mode="json")
            async def post(self, request: Any, name: str) -> Any:
                return await _who(request, name=name)

        class PlainView(ServerMethodView):
            @authenticated_by("api_key")
            async def get(self, request: Any, name: str) -> Any:
                return await _who(request)

        views: dict[str, Any] = {
            "key": authenticated_by("api_key")(_who),
            "worker": around(authenticated_by("api_key", callers={"worker"})(_who)),
            "basic": authenticated_by("http_basic")(_who),
            "session": authenticated_by("session", "api_key", response_mode="json")(_who),
            "token": authenticated_by("jwt")(_who),
            "signed-in": login_required(_who),
            "program": api_login_required(_who),
            "staff": staff_required(response_mode="json")(_who),
            "superuser": superuser_required(response_mode="json")(_who),
            "keyword": api_login_required(user_keyword="user_id")(_who),
        }
        for name, view in views.items():
            app.add_route(view, f"/{name}", name=name)
        app.add_route(View.as_view(), "/view/<name>")
        app.add_route(PlainView.as_view(), "/plain/<name>")
        return app

    def answers(self, app: OldmanServer, asked: list[tuple[str, str]], requests: dict[str, dict[str, Any]]) -> dict[tuple[str, str], Any]:
        """Everything a client sees of every request to every endpoint."""
        found: dict[tuple[str, str], Any] = {}
        with ReusableClient(app, port=None, loop=self.loop) as client:
            for method, path in asked:
                for name, request in requests.items():
                    _, response = getattr(client, method)(path, gather_request=False, follow_redirects=False, **request)
                    headers = {key: value for key, value in response.headers.items() if key != "date"}
                    found[path, name] = (response.status, response.text, headers)
        return found

    def compare(self, name: str, asked: list[tuple[str, str]], requests: Callable[[], dict[str, dict[str, Any]]]) -> set[int]:
        """Every answer has to be the one the check gives when it sees every request; the statuses there were."""
        methods, keys, session_enabled, answers_alone = LISTS[name]
        with self.subTest(methods=name), patch.dict(conf.__dict__, {"settings": auth_settings(keys)}):
            sent = requests()
            with patch.object(decorators, "credential_guard", lambda handler, check, **_: check):
                expected = self.answers(self.app(methods(), session_enabled=session_enabled), asked, sent)
            in_full = len(self.checked)
            self.checked.clear()
            answers = self.answers(self.app(methods(), session_enabled=session_enabled), asked, sent)
            spared = in_full - len(self.checked)
            self.checked.clear()

            self.assertEqual({}, {request: (answer, expected[request]) for request, answer in answers.items() if answer != expected[request]})
            statuses = {status for status, _, _ in answers.values()}
            self.assertLess(1, len(statuses))
            self.assertNotIn(500, statuses)
            self.assertEqual(len(answers), in_full)
            self.assertEqual(NATIVE and answers_alone, spared > 0)
            return statuses
        return set()


class KnownCredentialsTest(KnownCredentialsBase):
    def test_every_answer_is_the_one_the_full_check_gives(self) -> None:
        asked = [("get", path) for path in ("/key", "/worker", "/basic", "/session", "/token", "/view/a", "/plain/a")]
        for name in LISTS:
            tokens = "tokens" in name
            self.compare(name, asked, lambda tokens=tokens: REQUESTS | (token_requests() if tokens else {}))

    def test_so_it_is_where_a_user_has_to_be_signed_in(self) -> None:
        asked = [("get", path) for path in ("/signed-in", "/program", "/staff", "/superuser", "/keyword")] + [("post", "/view/a")]
        few = (
            "nothing",
            "the first key",
            "a wrong key",
            "Basic",
            "a stored session",
            "a stored session a middleware read",
            "a user a middleware wrote and a key",
        )
        for name in ("keys", "sessions, then keys", "tokens", "sessions, then tokens", "the project's own method, then tokens"):
            statuses = self.compare(
                name,
                asked,
                lambda: {
                    **{request: REQUESTS[request] for request in few},
                    "a browser": {"headers": {"accept": "text/html"}},
                    "a browser in another place": {"headers": {"accept": "text/html"}, "params": {"page": "2"}},
                    **token_requests(),
                },
            )
            self.assertLessEqual({302, 401} | ({200, 403} if "tokens" in name or "sessions" in name else set()), statuses)

    @unittest.skipUnless(NATIVE, "the server compares nothing itself here")
    def test_a_right_key_and_no_key_need_no_check(self) -> None:
        with (
            patch.dict(conf.__dict__, {"settings": auth_settings(KEYS)}),
            ReusableClient(self.app((APIKeyAuthentication(),)), port=None, loop=self.loop) as client,
        ):
            for path in ("/key", "/plain/a"):
                for key, status, checked in ((MONITOR, 200, []), (None, 401, []), ("nobody", 401, [path])):
                    with self.subTest(path=path, key=key):
                        self.checked.clear()
                        _, response = client.get(path, gather_request=False, headers={} if key is None else {"x-api-key": key})
                        self.assertEqual((status, checked), (response.status, self.checked))

    def test_a_session_the_project_put_there_itself_goes_before_a_key(self) -> None:
        with patch.dict(conf.__dict__, {"settings": auth_settings(KEYS)}):
            methods = resolve_authenticators(("session", "api_key"), session_enabled=True)
            app = self.app(methods, session_enabled=True, stored_sessions=False)
            with_session(app, signed_in_session)
            with ReusableClient(app, port=None, loop=self.loop) as client:
                _, response = client.get("/key", gather_request=False, headers={"x-api-key": MONITOR})
        self.assertEqual(403, response.status)  # signed in, and this view is for programs

    def test_a_method_may_be_any_object_with_a_name_and_authenticate(self) -> None:
        """A project's method need not have ``authenticate`` on its class."""
        method: Any = SimpleNamespace(name="ours", authenticate=lambda request: None)
        with patch.dict(conf.__dict__, {"settings": auth_settings(KEYS)}):
            app = self.app((method, APIKeyAuthentication()))
            with ReusableClient(app, port=None, loop=self.loop) as client:
                _, response = client.get("/key", gather_request=False, headers={"x-api-key": MONITOR})
        self.assertEqual(200, response.status)

    def test_another_check_put_on_the_framework_s_class_is_asked(self) -> None:
        with (
            patch.dict(conf.__dict__, {"settings": auth_settings(KEYS)}),
            patch.object(APIKeyAuthentication, "authenticate", lambda self, request: None),
        ):
            app = self.app((APIKeyAuthentication(),))
            with ReusableClient(app, port=None, loop=self.loop) as client:
                _, response = client.get("/key", gather_request=False, headers={"x-api-key": MONITOR})
        self.assertEqual(401, response.status)

    def test_a_view_that_is_given_the_user_is_left_as_it_was(self) -> None:
        with patch.object(decorators, "credential_guard") as guard:
            login_required(user_keyword="user_id")(_who)
            guard.assert_not_called()
            login_required(_who)
            guard.assert_called_once()

    def test_a_view_for_sessions_alone_is_left_as_it_was(self) -> None:
        """There is no header the server could compare."""
        with patch.object(decorators, "credential_guard") as guard:
            authenticated_by("session")(_who)
            guard.assert_not_called()
            authenticated_by("session", "jwt")(_who)
            guard.assert_called_once()

    def test_a_key_that_was_replaced_is_refused_at_once(self) -> None:
        after = "replaced-0123456789"

        def statuses() -> list[int]:
            return [client.get("/key", gather_request=False, headers={"x-api-key": key})[1].status for key in (MONITOR, after)]

        with patch.dict(conf.__dict__, {"settings": auth_settings(KEYS)}):
            app = self.app((APIKeyAuthentication(),))
            with ReusableClient(app, port=None, loop=self.loop) as client:
                self.assertEqual([200, 401], statuses())
                conf.__dict__["settings"] = auth_settings({"monitor": {"secret": after}})
                install_authentication(app, (APIKeyAuthentication(),), session_enabled=False)
                self.assertEqual([401, 200], statuses())
                install_authentication(app, (HeaderAuthentication(),), session_enabled=False)
                self.assertEqual([401, 401], statuses())


@unittest.skipUnless(NATIVE, "the server remembers nothing here")
class RememberedByTheServerTest(KnownCredentialsBase):
    """What the server remembers about a token ends when the check would have found out."""

    #: Long enough that nothing is asked again by itself while a test runs.
    INTERVAL = 600.0

    def setUp(self) -> None:
        super().setUp()
        self.settings = auth_settings(KEYS)
        self.settings.web.auth.jwt.revocation_check_interval = self.INTERVAL
        self.enterContext(patch.dict(conf.__dict__, {"settings": self.settings}))
        self.redis = MemoryRedis()
        self.enterContext(patch("oldman.web.security.store.security_redis_connection", AsyncMock(return_value=self.redis)))

    def serve(self, methods: Any = None) -> Callable[..., tuple[int, bool]]:
        """A service that takes tokens; ask it with one, to learn the status and whether the check ran."""
        client = self.enterContext(ReusableClient(self.app((JWTAuthentication(),) if methods is None else methods), port=None, loop=self.loop))

        def ask(token: str, path: str = "/token") -> tuple[int, bool]:
            self.checked.clear()
            _, response = client.get(path, gather_request=False, headers={"authorization": f"Bearer {token}"})
            return response.status, bool(self.checked)

        return ask

    def test_a_token_that_comes_again_needs_no_check(self) -> None:
        ask, token = self.serve(), issue_access_token(a_user()).token
        self.assertEqual([(200, True), (200, True), (200, False), (200, False)], [ask(token) for _ in range(4)])
        for path, answer in {"/signed-in": (200, False), "/program": (200, False), "/staff": (200, False), "/superuser": (403, True)}.items():
            with self.subTest(path=path):
                self.assertEqual(answer, ask(token, path))
        self.assertEqual(1, len(self.redis.reads))
        self.assertEqual((401, True), ask(token[:-1]))

    def test_a_revocation_made_here_counts_at_once(self) -> None:
        issued, other = issue_access_token(a_user()), issue_access_token(a_user(id=8))
        ask = self.serve()
        # Another application of this process, set up later: the server has to forget what it remembers for each.
        install_authentication(self.app(()), (JWTAuthentication(),), session_enabled=False)
        for revoke in (lambda: revoke_access_token(issued.claims), lambda: revoke_user_tokens(7)):
            for token in (issued.token, other.token):
                self.assertEqual((200, False), [ask(token) for _ in range(3)][-1])
            self.loop.run_until_complete(revoke())
            self.assertEqual([(401, True), (200, True)], [ask(issued.token), ask(other.token)])
            self.redis.values.clear()
            self.loop.run_until_complete(revoke_user_tokens(9))  # so that this token is asked about again, and is good again

    def test_one_method_may_serve_two_applications(self) -> None:
        method, issued = JWTAuthentication(), issue_access_token(a_user())
        ask = self.serve((method,))
        self.assertEqual((200, False), [ask(issued.token) for _ in range(3)][-1])
        install_authentication(self.app(()), (method,), session_enabled=False)
        self.loop.run_until_complete(revoke_access_token(issued.claims))
        self.assertEqual((401, True), ask(issued.token))

    def test_a_revocation_made_elsewhere_counts_after_the_interval(self) -> None:
        self.settings.web.auth.jwt.revocation_check_interval = 0.3
        ask, issued = self.serve(), issue_access_token(a_user())
        end = time.monotonic() + 30
        while ask(issued.token) != (200, False):  # on a busy machine two requests may take longer than the interval
            self.assertLess(time.monotonic(), end)
        self.redis.values[_revocation_keys(issued.claims)[1]] = "1"
        time.sleep(0.3)
        self.assertEqual((401, True), ask(issued.token))

    def test_a_token_expires_on_time(self) -> None:
        now = time.time()
        with patch("oldman.web.authentication.jwt.time.time", return_value=now - 897):
            token = issue_access_token(a_user()).token  # it has three seconds left at most
        ask = self.serve()
        self.assertEqual((200, False), [ask(token) for _ in range(3)][-1])
        time.sleep(max(0.0, now + 3.05 - time.time()))
        self.assertEqual((401, True), ask(token))

    def test_nothing_is_remembered_when_redis_is_to_be_asked_every_time(self) -> None:
        self.settings.web.auth.jwt.revocation_check_interval = 0
        ask, token = self.serve(), issue_access_token(a_user()).token
        self.assertEqual([(200, True)] * 4, [ask(token) for _ in range(4)])
        self.assertEqual(4, len(self.redis.reads))

    def test_a_projects_own_reading_of_tokens_is_asked_every_time(self) -> None:
        class OurTokens(JWTAuthentication):
            refused = False

            def authenticate(self, request: Any) -> Any:
                return None if self.refused else super().authenticate(request)

        method = OurTokens()
        ask, token = self.serve((method,)), issue_access_token(a_user()).token
        self.assertEqual([(200, True)] * 4, [ask(token) for _ in range(4)])
        method.refused = True
        self.assertEqual((401, True), ask(token))


if __name__ == "__main__":
    unittest.main()
