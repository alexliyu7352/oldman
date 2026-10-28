"""web.cors: the server's CORS policy, set one to one from the settings, and off while no origin is listed."""

from __future__ import annotations

import unittest
from typing import Any
from uuid import uuid4

from oldman_server import OldmanServer
from oldman_server.response import text
from pydantic import ValidationError

from oldman.conf.schemas import CORSConfig
from oldman.runtime.web import _cors_settings

PAGE = "https://app.example.com"
PREFLIGHT = {"origin": PAGE, "access-control-request-method": "POST"}


class CORSTest(unittest.IsolatedAsyncioTestCase):
    def app(self, **settings: Any) -> OldmanServer:
        app = OldmanServer(f"oldman-cors-{uuid4().hex}", configure_logging=False)
        self.addCleanup(OldmanServer.unregister_app, app)
        app.update_config(_cors_settings(CORSConfig(**settings)))

        @app.route("/items", methods=["GET", "POST"])
        async def items(_request):
            return text("items", headers={"vary": "accept-language"})

        return app

    def test_the_settings_map_one_to_one(self) -> None:
        config = CORSConfig(
            origins=[PAGE],
            allow_credentials=True,
            allow_methods=["GET", "POST"],
            allow_headers=["x-csrf-token"],
            expose_headers=["x-total"],
            max_age=30,
        )

        self.assertEqual(
            {
                "CORS_ORIGINS": [PAGE],
                "CORS_ALLOW_CREDENTIALS": True,
                "CORS_ALLOW_METHODS": ["GET", "POST"],
                "CORS_ALLOW_HEADERS": ["x-csrf-token"],
                "CORS_EXPOSE_HEADERS": ["x-total"],
                "CORS_MAX_AGE": 30,
            },
            _cors_settings(config),
        )
        self.assertIsNone(_cors_settings(CORSConfig())["CORS_ORIGINS"])

    async def test_nothing_is_added_while_no_origin_is_listed(self) -> None:
        app = self.app()

        _, response = await app.async_test_client.get("/items", headers={"origin": PAGE})

        self.assertNotIn("access-control-allow-origin", response.headers)
        self.assertEqual("accept-language", response.headers.get("vary"))

    async def test_a_listed_origin_is_echoed_and_every_answer_varies_by_origin(self) -> None:
        app = self.app(origins=[PAGE, "https://*.partner.example"])

        _, allowed = await app.async_test_client.get("/items", headers={"origin": PAGE})
        _, subdomain = await app.async_test_client.get("/items", headers={"origin": "https://shop.partner.example"})
        _, refused = await app.async_test_client.get("/items", headers={"origin": "https://evil.example.com"})
        _, plain = await app.async_test_client.get("/items")

        self.assertEqual(PAGE, allowed.headers.get("access-control-allow-origin"))
        self.assertEqual("https://shop.partner.example", subdomain.headers.get("access-control-allow-origin"))
        self.assertNotIn("access-control-allow-credentials", allowed.headers)
        for response in (allowed, refused, plain):
            # A cache must not hand one origin's answer to another, or to a request without Origin.
            self.assertEqual("accept-language, Origin", response.headers.get("vary"))
        for response in (refused, plain):
            self.assertNotIn("access-control-allow-origin", response.headers)

    async def test_any_origin_is_answered_with_a_star(self) -> None:
        app = self.app(origins=["*"])

        _, response = await app.async_test_client.get("/items", headers={"origin": "https://anyone.example"})

        self.assertEqual("*", response.headers.get("access-control-allow-origin"))

    async def test_a_preflight_is_answered_from_the_settings(self) -> None:
        app = self.app(origins=[PAGE])

        _, preflight = await app.async_test_client.options("/items", headers={**PREFLIGHT, "access-control-request-headers": "X-CSRF-Token"})

        self.assertEqual(204, preflight.status)
        self.assertEqual(PAGE, preflight.headers.get("access-control-allow-origin"))
        self.assertEqual("GET, HEAD, POST, PUT, PATCH, DELETE", preflight.headers.get("access-control-allow-methods"))
        # allow_headers unset: the headers the preflight asks for are allowed.
        self.assertEqual("X-CSRF-Token", preflight.headers.get("access-control-allow-headers"))
        self.assertEqual("600", preflight.headers.get("access-control-max-age"))

    async def test_with_credentials_no_answer_says_star(self) -> None:
        """A browser sends the preflight without credentials, then takes a * in its answer literally for the credentialed request.

        原来的中间件按“这个请求带没带凭据”决定 * 是不是通配，预检永远不带凭据，于是回 *，随后带凭据的真正请求被浏览器挡下。
        """
        app = self.app(origins=[PAGE], allow_credentials=True, allow_headers=["*"], expose_headers=["x-total"])

        _, preflight = await app.async_test_client.options("/items", headers={**PREFLIGHT, "access-control-request-headers": "X-CSRF-Token"})
        _, response = await app.async_test_client.get("/items", headers={"origin": PAGE, "authorization": "Bearer token"})

        self.assertEqual("X-CSRF-Token", preflight.headers.get("access-control-allow-headers"))
        self.assertEqual("true", response.headers.get("access-control-allow-credentials"))
        self.assertEqual("x-total", response.headers.get("access-control-expose-headers"))

    async def test_an_error_answer_carries_the_headers_too(self) -> None:
        """A page reading a 404 or a 500 sees the status instead of a CORS failure."""
        app = self.app(origins=[PAGE])

        _, missing = await app.async_test_client.get("/no-such-page", headers={"origin": PAGE})

        self.assertEqual(404, missing.status)
        self.assertEqual(PAGE, missing.headers.get("access-control-allow-origin"))

    def test_credentials_for_any_origin_are_refused_in_the_settings(self) -> None:
        with self.assertRaisesRegex(ValidationError, "allow_credentials"):
            CORSConfig(origins=["*"], allow_credentials=True)


if __name__ == "__main__":
    unittest.main()
