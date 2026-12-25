"""Signing in where the browser already has a session, through a real server app and an owned redis-server."""

from __future__ import annotations

import re
import tempfile
import unittest
import uuid
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, patch

from oldman_server import OldmanServer
from oldman_server.response import text

import oldman.conf as conf
from oldman.auth import AuthSettings
from oldman.auth.models import User
from oldman.conf.schemas import DefaultSettings
from oldman.providers.redis import RedisClientRegistry
from oldman.web.auth import LoginFlow, LoginRateLimit
from oldman.web.security.csrf import StatelessCSRFManager
from oldman.web.session import DefaultSessionInterface, Session, SessionData
from tests.redis_support import RedisProcess, owned_redis_config, require_redis_server
from tests.test_oldman_admin_runtime import MemoryWindowCounter

USERS = {
    name: User(id=number, username=name, display_name=name, is_active=True, is_staff=name == "boss", is_superuser=False)
    for number, name in enumerate(("alice", "boss"), start=1)
}


async def authenticate(_request: Any, *, username: str, password: str, **_options: Any) -> User | None:
    """Accept every known user whose password is "right"."""
    return USERS.get(username) if password == "right" else None


class SignInWithASessionTest(unittest.IsolatedAsyncioTestCase):
    """One browser is one cookie jar; each request sends the jar and keeps what the response sets."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._directory = tempfile.TemporaryDirectory()
        cls._redis = RedisProcess(require_redis_server(), Path(cls._directory.name), "login_sessions")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._redis.stop()
        cls._directory.cleanup()

    async def asyncSetUp(self) -> None:
        settings = DefaultSettings()
        settings.core.namespace = "login_sessions"
        self.enterContext(patch.dict(conf.__dict__, {"settings": settings}))
        self.registry = RedisClientRegistry(owned_redis_config(self._redis.socket_path, {"SESSION": 0}))
        self.addAsyncCleanup(self.registry.close)
        self.enterContext(patch("oldman.web.session.base.redis_client", self.registry))
        self.enterContext(patch("oldman.web.auth.login.authenticate_credentials", authenticate))
        self.enterContext(patch("oldman.web.auth.login.touch_last_login", AsyncMock()))
        self.enterContext(patch("oldman.web.auth.login.role_ids_for_login", AsyncMock(return_value=())))
        self.jar: dict[str, str] = {}
        self.counter = MemoryWindowCounter()

    async def install(self, *, enforce: bool = False, exclusive: bool = True) -> None:
        """A site's login at /login and one for staff only at /admin/login, over one session store."""
        await (await self.registry.using("SESSION").async_get_bin_conn()).flushdb()
        self.jar.clear()
        app = OldmanServer(f"login_sessions_{uuid.uuid4().hex}")
        self.addCleanup(OldmanServer.unregister_app, app)
        self.app = app
        self.sessions = DefaultSessionInterface(cookie_name="sid", session_model=SessionData)
        Session(app, self.sessions)
        StatelessCSRFManager(cast(Any, app), secret_key="login-sessions-test-secret", check_referer=False, enforce=enforce)

        async def render(request: Any, _page: str, **_context: Any) -> Any:
            return text(f"token={request.ctx.csrf_token};")

        auth_settings = AuthSettings()
        options: dict[str, Any] = {
            "home_path": "/home",
            "exclusive": exclusive,
            "auth_settings": auth_settings,
            "rate_limit": LoginRateLimit(auth_settings=auth_settings, counter=self.counter),
        }
        LoginFlow(login_path="/login", logout_path="/logout", **options).register_routes(app, render=render)
        LoginFlow(login_path="/admin/login", logout_path="/admin/logout", accept_user=lambda user: user.is_staff, **options).register_routes(
            app, render=render, is_authenticated=lambda request: bool(request.ctx.session.is_staff), name_prefix="admin_"
        )

    async def open(self, path: str) -> str:
        """Open a login page and return the token of its form."""
        _request, response = await self.app.async_test_client.get(path, cookies=self.jar, follow_redirects=False)
        self.jar.update({cookie.name: cookie.value or "" for cookie in response.cookies.jar})
        found = re.search("token=(.*?);", response.text)
        assert found is not None, (response.status, response.text)
        return found[1]

    async def submit(self, path: str, token: str, username: str, password: str = "right") -> tuple[int, str | None]:
        """Send a login form; the status and where it leads."""
        data = {"csrfmiddlewaretoken": token, "username": username, "password": password, "next": "/reports"}
        _request, response = await self.app.async_test_client.post(path, data=data, cookies=self.jar, follow_redirects=False)
        self.jar.update({cookie.name: cookie.value or "" for cookie in response.cookies.jar})
        return response.status, response.headers.get("location")

    async def active(self) -> dict[str, tuple[str, ...]]:
        return {name: await self.sessions.get_active_session_ids(user.id) for name, user in USERS.items()}

    async def test_a_login_form_left_open_in_another_tab_goes_on_like_the_page_does(self) -> None:
        """Its token was made for a visitor who had not signed in, so it used to end in "this page has expired"."""
        for enforce in (False, True):
            with self.subTest(enforce=enforce):
                await self.install(enforce=enforce)
                first_tab, second_tab = await self.open("/login"), await self.open("/login")
                self.assertEqual((302, "/reports"), await self.submit("/login", first_tab, "alice"))
                signed_in = await self.active()
                self.assertEqual(1, len(signed_in["alice"]))

                self.assertEqual((302, "/reports"), await self.submit("/login", second_tab, "alice"))
                # Nothing in the form is looked at: no second session, no change of user, no failed attempt.
                self.assertEqual((302, "/reports"), await self.submit("/login", second_tab, "boss"))
                self.assertEqual((302, "/reports"), await self.submit("/login", second_tab, "alice", "wrong"))
                self.assertEqual(signed_in, await self.active())
                self.assertEqual(signed_in["alice"], (self.jar["sid"],))
                self.assertEqual({}, self.counter.windows)

    async def test_signing_in_as_someone_else_ends_the_previous_users_session(self) -> None:
        """The browser loses that session's cookie, but the session stayed valid until it expired."""
        for exclusive in (True, False):
            with self.subTest(exclusive=exclusive):
                await self.install(exclusive=exclusive)
                elsewhere = await self.sessions.login(SessionData(user_id=1, username="alice", is_active=True))
                shared = await self.sessions.login(SessionData(user_id=1, username="alice", is_active=True))
                self.jar["sid"] = shared
                # The staff login lets a signed-in visitor who is not staff try another account.
                token = await self.open("/admin/login")
                self.assertEqual((302, "/reports"), await self.submit("/admin/login", token, "boss"))

                # Only this browser's session is gone: alice stays signed in on the other device.
                self.assertEqual({"alice": (elsewhere,), "boss": (self.jar["sid"],)}, await self.active())
                self.assertFalse(await self.sessions.validate_session(shared, 1))

    async def test_a_refused_sign_in_keeps_the_session_the_browser_has(self) -> None:
        await self.install()
        self.jar["sid"] = await self.sessions.login(SessionData(user_id=1, username="alice", is_active=True))
        token = await self.open("/admin/login")
        self.assertEqual(303, (await self.submit("/admin/login", token, "boss", "wrong"))[0])
        self.assertEqual({"alice": (self.jar["sid"],), "boss": ()}, await self.active())

    async def test_a_browser_that_is_not_signed_in_still_needs_the_forms_token(self) -> None:
        for enforce in (False, True):
            with self.subTest(enforce=enforce):
                await self.install(enforce=enforce)
                await self.open("/login")
                self.assertEqual(403, (await self.submit("/login", "", "alice"))[0])
                self.assertEqual(403, (await self.submit("/login", "made-up", "alice"))[0])
                self.assertEqual({"alice": (), "boss": ()}, await self.active())


if __name__ == "__main__":
    unittest.main()
