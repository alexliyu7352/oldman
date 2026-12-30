"""Bearer access tokens: issuing, reading, and authenticating requests with them."""

from __future__ import annotations

import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from oldman_server import OldmanServer
from oldman_server.response import json, text

import oldman.conf as conf
from oldman.conf.schemas import DefaultSettings
from oldman.security.jwt import jwt_encode
from oldman.web.authentication import (
    JWTAuthentication,
    install_authentication,
    issue_access_token,
    read_access_token,
    resolve_authenticators,
)
from oldman.web.request import bearer_credential
from tests.test_oldman_web_authentication import asked

SECRET = "access-token-test-secret-0123456789abcdef"


def jwt_settings(**overrides: object) -> DefaultSettings:
    settings = DefaultSettings()
    settings.web.auth.jwt.secret = SECRET
    for name, value in overrides.items():
        setattr(settings.web.auth.jwt, name, value)
    return settings


def a_user(**fields: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "id": 7,
        "username": "ops",
        "display_name": "",
        "is_active": True,
        "is_staff": True,
        "is_superuser": False,
    }
    values.update(fields)
    return SimpleNamespace(**values)


class MemoryRedis:
    """The commands access-token revocation issues, over one dict."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.expiries: dict[str, int | None] = {}
        self.reads: list[tuple[str, ...]] = []

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def mget(self, *keys: str) -> list[str | None]:
        self.reads.append(keys)
        return [self.values.get(key) for key in keys]

    async def set(self, key: str, value: object, ex: int | None = None) -> bool:
        self.values[key] = str(value)
        self.expiries[key] = ex
        return True


class JWTSettingsTestCase(unittest.TestCase):
    settings_overrides: dict[str, object] = {}

    def setUp(self) -> None:
        self.settings = jwt_settings(**self.settings_overrides)
        self.enterContext(patch.dict(conf.__dict__, {"settings": self.settings}))
        # Verification looks up revocation in Redis; never the developer's own instance.
        self.redis = MemoryRedis()
        self.enterContext(patch("oldman.web.security.store.security_redis_connection", AsyncMock(return_value=self.redis)))


class BearerCredentialTest(unittest.TestCase):
    def test_only_the_bearer_scheme_is_read(self) -> None:
        cases = {
            "Bearer abc": "abc",
            "bearer  abc ": "abc",
            "BEARER abc": "abc",
            "Token abc": None,
            "Basic YWxhZGRpbjpvcGVuc2VzYW1l": None,
            "Bearer": None,
            "abc": None,
        }
        for header, expected in cases.items():
            with self.subTest(header=header):
                self.assertEqual(expected, bearer_credential(SimpleNamespace(headers={"authorization": header})))
        self.assertIsNone(bearer_credential(SimpleNamespace(headers={})))


class IssueAccessTokenTest(JWTSettingsTestCase):
    def test_the_token_carries_the_user_snapshot_and_exactly_the_configured_lifetime(self) -> None:
        issued = issue_access_token(a_user())
        claims = read_access_token(issued.token)

        assert claims is not None
        self.assertEqual(
            ("7", "ops", "ops", True, False), (claims["sub"], claims["username"], claims["display_name"], claims["is_staff"], claims["is_superuser"])
        )
        self.assertEqual(900, claims["exp"] - claims["iat"])
        self.assertEqual(900, issued.expires_in)
        self.assertNotEqual(issued.claims["jti"], issue_access_token(a_user()).claims["jti"])

    def test_only_an_active_user_with_an_integer_id_gets_one(self) -> None:
        with self.assertRaises(ValueError):
            issue_access_token(a_user(is_active=False))
        with self.assertRaises(TypeError):
            issue_access_token(a_user(id="7"))

    def test_without_a_key_nothing_is_signed(self) -> None:
        self.settings.web.auth.jwt.secret = None
        with self.assertRaisesRegex(RuntimeError, "web.auth.jwt.secret"):
            issue_access_token(a_user())


class IssuerAndAudienceTest(JWTSettingsTestCase):
    settings_overrides = {"issuer": "auth", "audience": "billing"}

    def test_configured_issuer_and_audience_are_written_and_required(self) -> None:
        issued = issue_access_token(a_user())
        self.assertEqual(("auth", "billing"), (issued.claims["iss"], issued.claims["aud"]))
        self.assertIsNotNone(read_access_token(issued.token))

        self.settings.web.auth.jwt.audience = "reports"
        self.assertIsNone(read_access_token(issued.token))


class ReadAccessTokenTest(JWTSettingsTestCase):
    def sign(self, **changes: object) -> str:
        claims = dict(issue_access_token(a_user()).claims)
        for name, value in changes.items():
            if value is None:
                claims.pop(name)
            else:
                claims[name] = value
        return jwt_encode(claims, SECRET)

    def test_a_token_is_refused_unless_every_claim_is_there_with_its_type(self) -> None:
        cases = {
            "no subject": {"sub": None},
            "non-numeric subject": {"sub": "ops"},
            "no expiry": {"exp": None},
            "no token id": {"jti": None},
            "empty token id": {"jti": ""},
            "flag as text": {"is_staff": "yes"},
            "missing flag": {"is_superuser": None},
        }
        for label, changes in cases.items():
            with self.subTest(label):
                self.assertIsNone(read_access_token(self.sign(**changes)))

    def test_a_token_signed_to_live_longer_than_configured_is_refused(self) -> None:
        issued = issue_access_token(a_user())
        longer = self.sign(exp=issued.claims["iat"] + 3600)
        self.assertIsNone(read_access_token(longer))

    def test_expired_foreign_and_tampered_tokens_are_refused(self) -> None:
        with patch("oldman.web.authentication.jwt.time.time", return_value=1_000_000.0):
            expired = issue_access_token(a_user()).token
        foreign = jwt_encode(dict(issue_access_token(a_user()).claims), "another-key-" + "x" * 30)
        header, payload, signature = issue_access_token(a_user()).token.split(".")
        tampered = ".".join((header, payload, signature[:-2] + ("AA" if signature[-2:] != "AA" else "BB")))
        for label, token in (("expired", expired), ("foreign key", foreign), ("tampered", tampered)):
            with self.subTest(label):
                self.assertIsNone(read_access_token(token))


class JWTAuthenticationTest(JWTSettingsTestCase):
    def test_listing_jwt_without_a_key_stops_startup(self) -> None:
        self.settings.web.auth.jwt.secret = None
        with self.assertRaisesRegex(ValueError, "web.auth.jwt.secret"):
            resolve_authenticators(["jwt"], session_enabled=False)

    def test_requests_carrying_a_token_are_that_user_and_others_fall_through(self) -> None:
        import asyncio

        token = issue_access_token(a_user()).token
        method = JWTAuthentication()
        result = asyncio.run(asked(method, SimpleNamespace(headers={"authorization": f"Bearer {token}"})))
        assert result is not None
        self.assertEqual(("jwt", 7, "ops", True, False), (result.method, result.user.id, result.user.username, result.user.is_staff, result.ambient))
        self.assertIsNone(asyncio.run(asked(method, SimpleNamespace(headers={}))))
        self.assertIsNone(asyncio.run(asked(method, SimpleNamespace(headers={"authorization": "Bearer not-a-token"}))))


class AccessTokenRequestTest(JWTSettingsTestCase):
    """Real server requests through the pipeline, the permission layer and CSRF."""

    def build_app(self, name: str) -> OldmanServer:
        from oldman.web.auth import api_login_required, login_required
        from oldman.web.security.csrf import StatelessCSRFManager, csrf_protect

        app = OldmanServer(name)
        install_authentication(app, (JWTAuthentication(),), session_enabled=False)
        # A manager with no key: requests exempt from CSRF never reach it, others fail on the missing token.
        app.ctx.csrf = StatelessCSRFManager()

        @app.get("/me")
        @api_login_required(user_keyword="user_id")
        async def me(request, user_id: int | None = None):
            return json({"id": user_id, "method": request.ctx.auth.method})

        @app.get("/page")
        @login_required()
        async def page(request):
            return text("page")

        @app.post("/write")
        @csrf_protect()
        @login_required()
        async def write(request):
            return text("written")

        return app

    def test_a_token_reaches_protected_handlers_and_skips_csrf(self) -> None:
        app = self.build_app("access_token_requests")
        token = issue_access_token(a_user()).token
        with patch("oldman.web.authentication.jwt.time.time", return_value=1_000_000.0):
            expired = issue_access_token(a_user()).token
        try:
            _, me = app.test_client.get("/me", headers={"authorization": f"Bearer {token}"})
            _, other_scheme = app.test_client.get("/me", headers={"authorization": f"Token {token}"})
            _, stale = app.test_client.get("/page", headers={"authorization": f"Bearer {expired}", "accept": "*/*"})
            _, written = app.test_client.post("/write", headers={"authorization": f"Bearer {token}"})
            _, forged = app.test_client.post("/write")
        finally:
            OldmanServer.unregister_app(app)

        self.assertEqual((200, {"id": 7, "method": "jwt"}), (me.status, me.json))
        self.assertEqual(401, other_scheme.status)
        # An API client with an expired token gets JSON it can act on, not a redirect to a login page.
        self.assertEqual(401, stale.status)
        self.assertEqual(1401, stale.json["error_code"])
        self.assertEqual((200, "written"), (written.status, written.text))
        self.assertEqual(403, forged.status)

    def test_global_csrf_enforcement_lets_token_requests_through(self) -> None:
        from oldman.web.security.csrf import StatelessCSRFManager

        app = OldmanServer("access_token_global_csrf")
        install_authentication(app, (JWTAuthentication(),), session_enabled=False)
        manager = StatelessCSRFManager()
        app.ctx.csrf = manager
        manager.register_enforcement(app)

        @app.post("/hook")
        async def hook(request):
            return text("ok")

        token = issue_access_token(a_user()).token
        try:
            _, with_token = app.test_client.post("/hook", headers={"authorization": f"Bearer {token}"})
            _, without = app.test_client.post("/hook")
        finally:
            OldmanServer.unregister_app(app)

        self.assertEqual(200, with_token.status)
        self.assertEqual(403, without.status)


class RevocationTest(JWTSettingsTestCase):
    def test_a_revocation_cuts_off_tokens_issued_up_to_that_second(self) -> None:
        import asyncio

        from oldman.web.authentication import revoke_user_tokens

        method = JWTAuthentication()

        def issued_at(moment: float) -> str:
            with patch("oldman.web.authentication.jwt.time.time", return_value=moment):
                return issue_access_token(a_user()).token

        def accepted(token: str) -> bool:
            request = SimpleNamespace(headers={"authorization": f"Bearer {token}"})
            return asyncio.run(asked(method, request)) is not None

        import time

        now = float(int(time.time()))
        before, same_second, after = issued_at(now - 5), issued_at(now), issued_at(now + 1)
        with patch("oldman.web.authentication.jwt.time.time", return_value=now):
            asyncio.run(revoke_user_tokens(7))

        self.assertEqual((False, False, True), (accepted(before), accepted(same_second), accepted(after)))
        # The cutoff lives exactly as long as the longer-lived token, a refresh token, can.
        self.assertEqual({604800}, set(self.redis.expiries.values()))

    def test_another_users_revocation_does_not_touch_this_one(self) -> None:
        import asyncio

        from oldman.web.authentication import revoke_user_tokens

        token = issue_access_token(a_user()).token
        asyncio.run(revoke_user_tokens(8))
        self.assertIsNotNone(asyncio.run(asked(JWTAuthentication(), SimpleNamespace(headers={"authorization": f"Bearer {token}"}))))

    def test_an_unreachable_revocation_store_is_not_read_as_not_revoked(self) -> None:
        import asyncio

        from oldman_server.exceptions import ServiceUnavailable
        from redis.exceptions import ConnectionError as RedisConnectionError

        token = issue_access_token(a_user()).token
        broken = AsyncMock(side_effect=RedisConnectionError("down"))
        with patch("oldman.web.security.store.security_redis_connection", broken), self.assertRaises(ServiceUnavailable):
            asyncio.run(asked(JWTAuthentication(), SimpleNamespace(headers={"authorization": f"Bearer {token}"})))

    def test_a_service_that_signs_no_tokens_still_writes_the_cutoff(self) -> None:
        """An Admin without the jwt secret disabled a user, and the tokens the API service had issued stayed valid."""
        import asyncio

        from oldman.web.authentication import revoke_user_tokens

        secret = self.settings.web.auth.jwt.secret
        token = issue_access_token(a_user()).token
        self.settings.web.auth.jwt.secret = None
        asyncio.run(revoke_user_tokens(7))
        self.settings.web.auth.jwt.secret = secret

        request = SimpleNamespace(headers={"authorization": f"Bearer {token}"})
        self.assertIsNone(asyncio.run(asked(JWTAuthentication(), request)))


class RememberedTokenTest(JWTSettingsTestCase, unittest.IsolatedAsyncioTestCase):
    """A worker verifies a token once and asks Redis about it once per interval; what could change is still checked."""

    def setUp(self) -> None:
        super().setUp()
        self.method = JWTAuthentication()
        self.clock = 1000.0
        # Only the clock that module sees: asyncio's own loop would wait for ever on one that stands still.
        self.enterContext(patch("oldman.web.authentication.jwt.time", SimpleNamespace(monotonic=lambda: self.clock, time=time.time)))
        self.enterContext(patch("oldman.web.authentication.jwt._last_revocation", float("-inf")))

    async def accepted(self, token: str) -> bool:
        return await asked(self.method, SimpleNamespace(headers={"authorization": f"Bearer {token}"})) is not None

    async def test_a_projects_own_token_method_keeps_its_name(self) -> None:
        class PartnerToken(JWTAuthentication):
            name = "partner"

        token = issue_access_token(a_user()).token
        found = await asked(PartnerToken(), SimpleNamespace(headers={"authorization": f"Bearer {token}"}))
        assert found is not None
        self.assertEqual("partner", found.method)

    async def test_not_revoked_is_asked_once_per_interval(self) -> None:
        token = issue_access_token(a_user()).token
        for elapsed, reads in ((0.0, 1), (0.5, 1), (0.99, 1), (1.0, 2), (1.5, 2)):
            with self.subTest(elapsed=elapsed):
                self.clock = 1000.0 + elapsed
                self.assertTrue(await self.accepted(token))
                self.assertEqual(reads, len(self.redis.reads))

    async def test_the_server_is_told_once_per_check_and_only_until_the_next_one(self) -> None:
        """The interval counts from when Redis was asked, not from when the server was told."""
        server_knows = Mock()
        self.method._remember_in(server_knows)
        token = issue_access_token(a_user()).token
        for self.clock in (1000.0, 1000.9, 1000.95, 1001.0, 1001.5):
            self.assertTrue(await self.accepted(token))
        self.assertEqual([(1001.0, 1000.0), (1002.0, 1001.0)], [(told.args[3], told.kwargs["began"]) for told in server_knows.remember.mock_calls])

    async def test_an_interval_of_zero_asks_every_time(self) -> None:
        self.settings.web.auth.jwt.revocation_check_interval = 0
        self.method = JWTAuthentication()
        token = issue_access_token(a_user()).token
        for _ in range(3):
            self.assertTrue(await self.accepted(token))
        self.assertEqual(3, len(self.redis.reads))

    async def test_a_revocation_made_here_counts_at_once_and_one_made_elsewhere_within_the_interval(self) -> None:
        from oldman.web.authentication import revoke_access_token, revoke_user_tokens
        from oldman.web.authentication.jwt import _revocation_keys

        for revoke in (lambda issued: revoke_access_token(issued.claims), lambda issued: revoke_user_tokens(7)):
            self.clock += 0.1  # after the revocation before it, which would have the token asked about anyway
            issued = issue_access_token(a_user())
            self.assertTrue(await self.accepted(issued.token))
            self.clock += 0.1
            await revoke(issued)
            self.assertFalse(await self.accepted(issued.token))
            self.redis.values.clear()

        elsewhere = issue_access_token(a_user())
        self.clock += 0.1
        self.assertTrue(await self.accepted(elsewhere.token))
        self.redis.values[_revocation_keys(elsewhere.claims)[1]] = "1"
        self.clock += 0.9
        self.assertTrue(await self.accepted(elsewhere.token))
        self.clock += 0.1
        self.assertFalse(await self.accepted(elsewhere.token))

    async def test_an_answer_read_before_a_revocation_is_not_kept(self) -> None:
        """The read was under way when the token was revoked: this request got the old answer, the next must not."""
        import asyncio

        from oldman.web.authentication import revoke_access_token

        issued = issue_access_token(a_user())
        answered = asyncio.Event()
        read = self.redis.mget

        async def slow(*keys: str) -> list[str | None]:
            values = await read(*keys)
            await answered.wait()
            return values

        with patch.object(self.redis, "mget", slow):
            first = asyncio.create_task(self.accepted(issued.token))
            await asyncio.sleep(0.01)
            self.clock += 0.1
            await revoke_access_token(issued.claims)
            self.clock += 0.1
            answered.set()
            await first
        self.assertFalse(await self.accepted(issued.token))

    async def test_a_remembered_token_still_expires(self) -> None:
        issued = issue_access_token(a_user())
        self.assertTrue(await self.accepted(issued.token))
        with patch("oldman.web.authentication.jwt.time.time", return_value=issued.claims["exp"] + 1.0):
            self.assertFalse(await self.accepted(issued.token))

    async def test_requests_that_arrive_together_share_one_read(self) -> None:
        import asyncio

        tokens = [issue_access_token(a_user(id=number)).token for number in range(1, 41)]
        from oldman.web.authentication import revoke_user_tokens

        await revoke_user_tokens(5)
        self.clock += 0.1
        accepted = await asyncio.gather(*(self.accepted(token) for token in tokens))
        self.assertEqual([number != 5 for number in range(1, 41)], accepted)
        self.assertEqual(1, len(self.redis.reads))


class MergedReadsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        from oldman.providers.redis.merged import MergedReads

        self.redis = MemoryRedis()
        self.redis.values = {f"k{number}": str(number) for number in range(1000)}
        self.reads = MergedReads(AsyncMock(return_value=self.redis))

    async def test_each_caller_gets_its_own_keys_and_a_burst_is_split(self) -> None:
        import asyncio

        from oldman.providers.redis.merged import MAX_CALLERS

        found = await asyncio.gather(*(self.reads.mget(f"k{number}", "missing", f"k{number + 1}") for number in range(MAX_CALLERS + 5)))
        self.assertEqual([[str(number), None, str(number + 1)] for number in range(MAX_CALLERS + 5)], found)
        self.assertEqual([MAX_CALLERS * 3, 15], [len(keys) for keys in self.redis.reads])

    async def test_a_failed_read_fails_its_callers_and_not_the_next(self) -> None:
        import asyncio

        with patch.object(self.redis, "mget", AsyncMock(side_effect=ConnectionError("down"))):
            failed = await asyncio.gather(self.reads.mget("k1"), self.reads.mget("k2"), return_exceptions=True)
        self.assertEqual([ConnectionError, ConnectionError], [type(error) for error in failed])
        self.assertEqual(["1"], await self.reads.mget("k1"))

    async def test_nobody_waits_for_a_failure_of_their_own(self) -> None:
        """With Redis down each read takes its time to fail; a burst of several reads fails with the first."""
        import asyncio

        from oldman.providers.redis.merged import MAX_CALLERS

        tried = 0

        async def down(*_keys: str) -> list[str | None]:
            nonlocal tried
            tried += 1
            await asyncio.sleep(0)
            raise ConnectionError("down")

        with patch.object(self.redis, "mget", down):
            failed = await asyncio.gather(*(self.reads.mget("k1") for _ in range(MAX_CALLERS * 3)), return_exceptions=True)
        self.assertEqual({ConnectionError}, {type(error) for error in failed})
        self.assertEqual(1, tried)

    async def test_a_caller_that_went_away_does_not_disturb_the_others(self) -> None:
        import asyncio

        async def ask(key: str) -> list[str | None]:
            return await self.reads.mget(key)

        gone, stays = asyncio.create_task(ask("k1")), asyncio.create_task(ask("k2"))
        await asyncio.sleep(0)
        gone.cancel()
        self.assertEqual(["2"], await stays)
        self.assertTrue(gone.cancelled())

    def test_it_serves_the_next_event_loop_after_one_died_waiting(self) -> None:
        import asyncio

        async def hang(*_keys: str) -> list[str | None]:
            await asyncio.Event().wait()
            return []

        async def abandoned() -> None:
            with patch.object(self.redis, "mget", hang):
                self.reads.mget("k1")
                await asyncio.sleep(0)

        async def read() -> list[str | None]:
            return await self.reads.mget("k1")

        asyncio.run(abandoned())
        self.assertEqual(["1"], asyncio.run(asyncio.wait_for(read(), 2)))


class JWTSettingsValidationTest(unittest.TestCase):
    def test_a_short_key_is_refused_and_the_old_unused_setting_is_gone(self) -> None:
        settings = DefaultSettings()
        with self.assertRaisesRegex(ValueError, "32 characters"):
            type(settings.web.auth.jwt).model_validate({"secret": "short"})
        self.assertFalse(hasattr(settings.web.security, "token_expire_time"))


if __name__ == "__main__":
    unittest.main()
