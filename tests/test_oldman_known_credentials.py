"""A fixed credential is compared by the server itself; every answer stays the one the full check gives."""

from __future__ import annotations

import asyncio
import importlib.util
import unittest
from functools import wraps
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from oldman_server import OldmanServer
from oldman_server.response import json
from oldman_server.testing.reusable import ReusableClient
from oldman_server.views import HTTPMethodView as ServerMethodView

import oldman.conf as conf
from oldman.conf.schemas import AuthConfig, DefaultSettings
from oldman.web.auth import authenticated_by, decorators
from oldman.web.authentication import (
    APIKeyAuthentication,
    Authentication,
    HTTPBasicAuthentication,
    install_authentication,
    issue_access_token,
    record_authentication,
    resolve_authenticators,
)
from oldman.web.http import HTTPMethodView
from oldman.web.session import DefaultSessionInterface, Session
from tests.test_oldman_web_authentication import HeaderAuthentication, signed_in_session, with_session
from tests.test_oldman_web_http_basic_authentication import basic
from tests.test_oldman_web_jwt_authentication import MemoryRedis, a_user

NATIVE = importlib.util.find_spec("oldman_server.native._native") is not None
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
    "tokens": (lambda: resolve_authenticators(("jwt",), session_enabled=False), KEYS, False, False),
    "tokens, then keys": (lambda: resolve_authenticators(("jwt", "api_key"), session_enabled=False), KEYS, False, True),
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


async def _who(request: Any) -> Any:
    auth, user = request.ctx.auth, request.ctx.user
    return json({"method": auth.method, "caller": auth.caller, "user": user.id, "written": sorted(vars(request.ctx))})


def around(handler: Any) -> Any:
    """A decorator of the project's that waits for the view inside it."""

    @wraps(handler)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        response = await handler(*args, **kwargs)
        response.headers["x-around"] = "1"
        return response

    return wrapper


class KnownCredentialsTest(unittest.TestCase):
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

        class PlainView(ServerMethodView):
            @authenticated_by("api_key")
            async def get(self, request: Any, name: str) -> Any:
                return await _who(request)

        views: dict[str, Any] = {
            "key": authenticated_by("api_key")(_who),
            "worker": around(authenticated_by("api_key", callers={"worker"})(_who)),
            "basic": authenticated_by("http_basic")(_who),
            "session": authenticated_by("session", "api_key", response_mode="json")(_who),
        }
        for name, view in views.items():
            app.add_route(view, f"/{name}", name=name)
        app.add_route(View.as_view(), "/view/<name>")
        app.add_route(PlainView.as_view(), "/plain/<name>")
        return app

    PATHS = ("/key", "/worker", "/basic", "/session", "/view/a", "/plain/a")

    def answers(self, app: OldmanServer) -> dict[tuple[str, str], Any]:
        """Everything a client sees of every request to every endpoint."""
        found: dict[tuple[str, str], Any] = {}
        bearer = {"authorization": f"Bearer {issue_access_token(a_user()).token}"}
        requests = REQUESTS | {"a token": {"headers": bearer}, "a token and a key": {"headers": bearer | {"x-api-key": MONITOR}}}
        with ReusableClient(app, port=None, loop=self.loop) as client:
            for path in self.PATHS:
                for name, request in requests.items():
                    _, response = client.get(path, gather_request=False, **request)
                    headers = {key: value for key, value in response.headers.items() if key != "date"}
                    found[path, name] = (response.status, response.text, headers)
        return found

    def test_every_answer_is_the_one_the_full_check_gives(self) -> None:
        for name, (methods, keys, session_enabled, answers_alone) in LISTS.items():
            with self.subTest(methods=name), patch.dict(conf.__dict__, {"settings": auth_settings(keys)}):
                with patch.object(decorators, "credential_guard", lambda handler, check, **_: check):
                    expected = self.answers(self.app(methods(), session_enabled=session_enabled))
                in_full = len(self.checked)
                self.checked.clear()
                answers = self.answers(self.app(methods(), session_enabled=session_enabled))
                spared = in_full - len(self.checked)
                self.checked.clear()

                self.assertEqual({}, {request: (answer, expected[request]) for request, answer in answers.items() if answer != expected[request]})
                self.assertLess(1, len({status for status, _, _ in answers.values()}))
                self.assertNotIn(500, {status for status, _, _ in answers.values()})
                self.assertEqual(len(answers), in_full)
                self.assertEqual(NATIVE and answers_alone, spared > 0)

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

    def test_a_view_for_no_fixed_credential_is_left_as_it_was(self) -> None:
        """The server would look at every request with a token in vain."""
        with patch.object(decorators, "credential_guard") as guard:
            authenticated_by("jwt")(_who)
            authenticated_by("session")(_who)
            guard.assert_not_called()
            authenticated_by("jwt", "http_basic")(_who)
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


if __name__ == "__main__":
    unittest.main()
