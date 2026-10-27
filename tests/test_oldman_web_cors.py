"""web.cors: CORS response headers for the listed origins, and nothing installed while the list is empty."""

from __future__ import annotations

import unittest
from typing import Any
from uuid import uuid4

from pydantic import ValidationError
from sanic import Sanic
from sanic.response import text

from oldman.conf.schemas import CORSConfig
from oldman.web.cors import install_cors
from oldman.web.routing import add_head_and_options_routes

PAGE = "https://app.example.com"


def make_app(config: CORSConfig) -> Sanic:
    app = Sanic(f"oldman-cors-{uuid4().hex}", configure_logging=False)
    # Sanic would otherwise start Sanic-Ext on its own, which has a CORS of its own.
    app.config.AUTO_EXTEND = False

    @app.route("/items", methods=["GET", "POST"])
    async def items(_request):
        return text("items", headers={"vary": "accept-language"})

    add_head_and_options_routes(app)
    install_cors(app, config)
    return app


class CORSTest(unittest.IsolatedAsyncioTestCase):
    def app(self, **settings: Any) -> Sanic:
        app = make_app(CORSConfig(**settings))
        self.addCleanup(Sanic.unregister_app, app)
        return app

    def test_nothing_is_installed_while_no_origin_is_allowed(self) -> None:
        app = Sanic(f"oldman-cors-off-{uuid4().hex}", configure_logging=False)
        self.addCleanup(Sanic.unregister_app, app)

        install_cors(app, CORSConfig())

        self.assertEqual(0, len(app.response_middleware))

    async def test_an_allowed_origin_is_echoed_and_added_to_vary(self) -> None:
        app = self.app(allowed_origins=[PAGE, "https://other.example.com"])

        _, allowed = await app.asgi_client.get("/items", headers={"origin": PAGE})
        _, refused = await app.asgi_client.get("/items", headers={"origin": "https://evil.example.com"})
        _, plain = await app.asgi_client.get("/items")

        self.assertEqual(PAGE, allowed.headers.get("access-control-allow-origin"))
        self.assertEqual("accept-language, origin", allowed.headers.get("vary"))
        self.assertNotIn("access-control-allow-credentials", allowed.headers)
        for response in (refused, plain):
            self.assertNotIn("access-control-allow-origin", response.headers)
            self.assertEqual("accept-language", response.headers.get("vary"))

    async def test_any_origin_echoes_the_caller(self) -> None:
        app = self.app(allowed_origins=["*"])

        _, response = await app.asgi_client.get("/items", headers={"origin": "https://anyone.example"})

        self.assertEqual("https://anyone.example", response.headers.get("access-control-allow-origin"))

    async def test_a_preflight_gets_the_methods_headers_and_max_age(self) -> None:
        app = self.app(allowed_origins=[PAGE], max_age=600)

        _, preflight = await app.asgi_client.options(
            "/items", headers={"origin": PAGE, "access-control-request-method": "POST", "access-control-request-headers": "X-CSRF-Token"}
        )
        _, not_preflight = await app.asgi_client.options("/items", headers={"origin": PAGE})

        self.assertEqual(204, preflight.status)
        self.assertEqual(PAGE, preflight.headers.get("access-control-allow-origin"))
        self.assertEqual("GET,HEAD,OPTIONS,POST", preflight.headers.get("access-control-allow-methods"))
        self.assertEqual("*", preflight.headers.get("access-control-allow-headers"))
        self.assertEqual("600", preflight.headers.get("access-control-max-age"))
        self.assertNotIn("access-control-allow-origin", not_preflight.headers)

    async def test_with_credentials_the_wildcards_become_lists(self) -> None:
        app = self.app(allowed_origins=[PAGE], allow_credentials=True, allowed_headers=["*", "x-csrf-token"], exposed_headers=["*", "x-total"])
        credentials = {"origin": PAGE, "authorization": "Bearer token"}

        _, response = await app.asgi_client.get("/items", headers=credentials)
        _, preflight = await app.asgi_client.options(
            "/items", headers={**credentials, "access-control-request-method": "POST", "access-control-request-headers": "X-CSRF-Token, X-Other"}
        )
        _, anonymous = await app.asgi_client.get("/items", headers={"origin": PAGE})

        self.assertEqual("true", response.headers.get("access-control-allow-credentials"))
        self.assertEqual("*,x-total", response.headers.get("access-control-expose-headers"))
        self.assertEqual("x-csrf-token", preflight.headers.get("access-control-allow-headers"))
        self.assertEqual("*", anonymous.headers.get("access-control-expose-headers"))

    def test_credentials_for_any_origin_are_refused_in_the_settings(self) -> None:
        with self.assertRaisesRegex(ValidationError, "allow_credentials"):
            CORSConfig(allowed_origins=["*"], allow_credentials=True)


if __name__ == "__main__":
    unittest.main()
