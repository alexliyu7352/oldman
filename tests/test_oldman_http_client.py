"""Unified HTTP response and real backend matrix tests."""

from __future__ import annotations

import asyncio
import datetime
import gzip
import ipaddress
import socket
import ssl
import tempfile
import time
import unittest
import zlib
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import asynccontextmanager
from http.cookiejar import Cookie, CookieJar, MozillaCookieJar
from http.cookies import SimpleCookie
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import aiohttp
import brotli
import httpx
import zstandard
from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from curl_cffi import CurlError
from curl_cffi.requests.exceptions import ImpersonateError
from multidict import CIMultiDict

from oldman.contrib.http import (
    ClientType,
    HttpContentDecodingError,
    HttpHeaders,
    HttpMethod,
    HttpRangeError,
    HttpResponse,
    HttpStatusError,
    HttpStreamConsumedError,
    HttpStreamResponse,
    MultiHttpClient,
    ReconnectStreamResponse,
)
from tests.raw_http_origin import RawOrigin, chunk_frame, requested_range, response_head

STREAM_BODY = "第一行\nsecond\r\n末行".encode()
RANGE_BODY = b"abcdefghijklmnopqrstuvwxyz"
HTTP_ONLY_ATTR = "HTTPOnly"
TLS_VERIFY_ERRORS = (aiohttp.ClientConnectionError, httpx.TransportError, CurlError)


def self_signed_server_context(directory: Path) -> ssl.SSLContext:
    """Create one localhost certificate and return a server-side TLS context."""

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .sign(private_key, hashes.SHA256())
    )
    key_path = directory / "key.pem"
    certificate_path = directory / "certificate.pem"
    key_path.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    certificate_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate_path, key_path)
    return context


def scoped_cookie(
    value: str | None,
    path: str,
    name: str = "session",
    *,
    domain: str = "127.0.0.1",
    domain_specified: bool = False,
    secure: bool = False,
) -> Cookie:
    """Build one host-only test cookie for the local HTTP server."""

    return Cookie(
        version=0,
        name=name,
        value=value,
        port=None,
        port_specified=False,
        domain=domain,
        domain_specified=domain_specified,
        domain_initial_dot=domain.startswith("."),
        path=path,
        path_specified=True,
        secure=secure,
        expires=None,
        discard=True,
        comment=None,
        comment_url=None,
        rest={},
        rfc2109=False,
    )


class IterationCountingCookieJar(CookieJar):
    """Count full external-jar scans while retaining real CookieJar behavior."""

    def __init__(self) -> None:
        """Initialize an empty real jar and its scan counter."""

        super().__init__()
        self.iteration_count = 0

    def __iter__(self) -> Iterator[Cookie]:
        """Record each complete-jar iteration requested by the client."""

        self.iteration_count += 1
        return super().__iter__()


class HttpResponseContractTest(unittest.IsolatedAsyncioTestCase):
    """Verify backend-neutral response behavior without network I/O."""

    async def test_initializing_a_client_logs_its_backend_once(self) -> None:
        """MultiHttpClient and its backend each used to log the same initialization."""
        client = MultiHttpClient(ClientType.HTTPX, max_connections=3)
        try:
            with self.assertLogs("default", level="INFO") as logs:
                await client.init_client()
        finally:
            await client.close_client()
        self.assertEqual(1, sum("max connections: 3" in line for line in logs.output), logs.output)

    def test_headers_preserve_duplicates_and_ignore_name_case(self) -> None:
        """Headers expose joined and repeated views without mutation."""

        headers = HttpHeaders([("X-Test", "one"), ("x-test", "two"), ("Content-Type", "text/plain")])

        self.assertEqual("one, two", headers["X-TEST"])
        self.assertEqual(["one", "two"], headers.get_list("x-test"))
        self.assertEqual(
            [("x-test", "one"), ("x-test", "two"), ("content-type", "text/plain")],
            headers.multi_items(),
        )
        with self.assertRaises(TypeError):
            headers["x-test"] = "changed"  # type: ignore[index]

    def test_buffered_response_has_sync_body_and_status_api(self) -> None:
        """Buffered responses decode synchronously and raise one status error."""

        response = HttpResponse(
            status_code=404,
            url="https://example.test/missing",
            headers={"Content-Type": "text/plain; charset=iso-8859-1"},
            raw_content=b"caf\xe9",
            reason="Not Found",
        )

        self.assertEqual(b"caf\xe9", response.read())
        self.assertEqual(b"caf\xe9", response.raw_content())
        self.assertEqual("café", response.text)
        self.assertFalse(response.ok)
        self.assertFalse(response.is_success)
        with self.assertRaises(HttpStatusError) as raised:
            response.raise_for_status()
        self.assertIs(response, raised.exception.response)

    async def test_stream_response_rechunks_decodes_lines_and_closes_once(self) -> None:
        """The common stream layer handles backend chunks and idempotent close."""

        close_calls = 0

        async def iter_bytes() -> AsyncIterator[bytes]:
            """Split UTF-8 code points and newlines across source chunks."""

            for chunk in (STREAM_BODY[:2], STREAM_BODY[2:7], STREAM_BODY[7:13], STREAM_BODY[13:]):
                yield chunk

        async def close() -> None:
            """Count close calls from the unified response."""

            nonlocal close_calls
            close_calls += 1

        response = HttpStreamResponse(
            status_code=200,
            url="https://example.test/stream",
            headers={"Content-Type": "text/plain; charset=utf-8"},
            iter_raw=iter_bytes,
            close=close,
        )

        chunks = [chunk async for chunk in response.aiter_raw(3)]
        self.assertEqual(STREAM_BODY, b"".join(chunks))
        self.assertTrue(all(0 < len(chunk) <= 3 for chunk in chunks))

        response = HttpStreamResponse(
            status_code=200,
            url="https://example.test/stream",
            headers={"Content-Type": "text/plain; charset=utf-8"},
            iter_raw=iter_bytes,
            close=close,
        )
        self.assertEqual(["第一行", "second", "末行"], [line async for line in response.aiter_lines(2)])
        await response.aclose()
        await response.aclose()
        self.assertTrue(response.closed)
        self.assertEqual(1, close_calls)

    async def test_raw_content_reads_the_complete_raw_stream_without_manual_joining(self) -> None:
        """The full raw body API is cached and cannot follow partial iteration."""

        compressed = gzip.compress(STREAM_BODY)

        async def iter_raw() -> AsyncIterator[bytes]:
            """Yield one compressed body in deliberately small pieces."""

            for offset in range(0, len(compressed), 5):
                yield compressed[offset : offset + 5]

        async def close() -> None:
            """Provide the no-op close required by the stream contract."""

        response = HttpStreamResponse(
            status_code=200,
            url="https://example.test/compressed",
            headers={"Content-Encoding": "gzip"},
            iter_raw=iter_raw,
            close=close,
            decode_content=True,
        )

        self.assertEqual(compressed, await response.raw_content())
        self.assertEqual(STREAM_BODY, await response.aread())
        self.assertEqual(compressed, await response.raw_content())

        partially_consumed = HttpStreamResponse(
            status_code=200,
            url="https://example.test/compressed",
            headers={"Content-Encoding": "gzip"},
            iter_raw=iter_raw,
            close=close,
            decode_content=True,
        )
        iterator = cast(AsyncGenerator[bytes, None], partially_consumed.aiter_raw())
        await anext(iterator)
        await iterator.aclose()
        with self.assertRaises(HttpStreamConsumedError):
            await partially_consumed.raw_content()

    async def test_unknown_content_encoding_keeps_raw_body_available(self) -> None:
        """Unsupported decoding fails explicitly without hiding the raw bytes."""

        async def iter_raw() -> AsyncIterator[bytes]:
            """Yield bytes marked with an unavailable content encoding."""

            yield b"encoded"

        async def close() -> None:
            """Provide the no-op close required by the stream contract."""

        response = HttpStreamResponse(
            status_code=200,
            url="https://example.test/encoded",
            headers={"Content-Encoding": "unsupported"},
            iter_raw=iter_raw,
            close=close,
            decode_content=True,
        )

        self.assertEqual(b"encoded", await response.raw_content())
        with self.assertRaises(HttpContentDecodingError):
            await response.aread()

        buffered = HttpResponse(
            status_code=200,
            url="https://example.test/encoded",
            headers={"Content-Encoding": "unsupported"},
            raw_content=b"encoded",
            decode_content=True,
        )
        self.assertEqual(b"encoded", buffered.raw_content())
        with self.assertRaises(HttpContentDecodingError):
            _ = buffered.content

    def test_truncated_gzip_is_rejected_even_when_plaintext_was_recovered(self) -> None:
        """A missing gzip trailer must not be treated as a complete response."""

        compressed = gzip.compress(STREAM_BODY)
        response = HttpResponse(
            status_code=200,
            url="https://example.test/truncated",
            headers={"Content-Encoding": "gzip"},
            raw_content=compressed[:-8],
            decode_content=True,
        )

        with self.assertRaises(HttpContentDecodingError):
            _ = response.content

    async def test_an_empty_body_with_a_content_encoding_is_empty_not_truncated(self) -> None:
        """204, 304, HEAD and Content-Length: 0 may carry Content-Encoding with no body at all."""

        async def no_body() -> AsyncIterator[bytes]:
            """Yield nothing, as a bodiless response does."""

            return
            yield b""

        async def close() -> None:
            """Provide the no-op close required by the stream contract."""

        for encoding in ("gzip", "deflate", "br", "zstd", "gzip, br"):
            with self.subTest(encoding=encoding):
                buffered = HttpResponse(
                    status_code=304, url="https://example.test/empty", headers={"Content-Encoding": encoding}, decode_content=True
                )
                self.assertEqual(b"", buffered.content)
                streamed = HttpStreamResponse(
                    status_code=204,
                    url="https://example.test/empty",
                    headers={"Content-Encoding": encoding},
                    iter_raw=no_body,
                    close=close,
                    decode_content=True,
                )
                self.assertEqual(b"", await streamed.aread())

    async def test_brotli_and_zstd_are_decoded_and_truncation_is_rejected(self) -> None:
        """br and zstd decode buffered and streamed bodies; a cut-off body is not a complete response."""

        zstd_frames = zstandard.ZstdCompressor().compress(STREAM_BODY) + zstandard.ZstdCompressor().compress(b"second-frame")
        cases = {
            "br": (brotli.compress(STREAM_BODY), STREAM_BODY),
            "zstd": (zstd_frames, STREAM_BODY + b"second-frame"),
        }
        for encoding, (compressed, expected) in cases.items():
            with self.subTest(encoding=encoding):
                buffered = HttpResponse(
                    status_code=200,
                    url="https://example.test/encoded",
                    headers={"Content-Encoding": encoding},
                    raw_content=compressed,
                    decode_content=True,
                )
                self.assertEqual(expected, buffered.content)

                async def iter_raw(data: bytes = compressed) -> AsyncIterator[bytes]:
                    """Expose the compressed body in small network chunks."""

                    for offset in range(0, len(data), 7):
                        yield data[offset : offset + 7]

                async def close() -> None:
                    """Provide the no-op close required by the stream contract."""

                streamed = HttpStreamResponse(
                    status_code=200,
                    url="https://example.test/encoded",
                    headers={"Content-Encoding": encoding},
                    iter_raw=iter_raw,
                    close=close,
                    decode_content=True,
                )
                self.assertEqual(expected, b"".join([chunk async for chunk in streamed.aiter_bytes()]))

                truncated = HttpResponse(
                    status_code=200,
                    url="https://example.test/truncated",
                    headers={"Content-Encoding": encoding},
                    raw_content=compressed[:-4],
                    decode_content=True,
                )
                with self.assertRaises(HttpContentDecodingError):
                    _ = truncated.content

                corrupt = HttpResponse(
                    status_code=200,
                    url="https://example.test/corrupt",
                    headers={"Content-Encoding": encoding},
                    raw_content=b"not-a-compressed-body",
                    decode_content=True,
                )
                with self.assertRaises(HttpContentDecodingError):
                    _ = corrupt.content

    def test_concatenated_gzip_and_deflate_members_are_all_decoded(self) -> None:
        """Every compressed member belongs to the response representation."""

        first = b"first-member"
        second = b"second-member"
        gzip_response = HttpResponse(
            status_code=200,
            url="https://example.test/concatenated-gzip",
            headers={"Content-Encoding": "gzip"},
            raw_content=gzip.compress(first) + gzip.compress(second),
            decode_content=True,
        )
        deflate_response = HttpResponse(
            status_code=200,
            url="https://example.test/concatenated-deflate",
            headers={"Content-Encoding": "deflate"},
            raw_content=zlib.compress(first) + zlib.compress(second),
            decode_content=True,
        )

        self.assertEqual(first + second, gzip_response.content)
        self.assertEqual(first + second, deflate_response.content)

    async def test_streaming_gzip_handles_a_member_boundary_between_chunks(self) -> None:
        """A network chunk boundary may coincide with a gzip member boundary."""

        first = gzip.compress(b"first")
        second = gzip.compress(b"second")

        async def iter_raw() -> AsyncIterator[bytes]:
            """Split the encoded body exactly between its two members."""

            yield first
            yield second

        async def close() -> None:
            """Provide the no-op close required by the stream contract."""

        response = HttpStreamResponse(
            status_code=200,
            url="https://example.test/concatenated-gzip",
            headers={"Content-Encoding": "gzip"},
            iter_raw=iter_raw,
            close=close,
            decode_content=True,
        )

        self.assertEqual(b"firstsecond", await response.aread())

    def test_truncated_or_garbage_final_compressed_member_is_rejected(self) -> None:
        """A valid first member cannot hide a corrupt trailing member."""

        valid = gzip.compress(b"first")
        truncated = gzip.compress(b"second")[:-4]
        for raw_content in (valid + truncated, valid + b"not-a-gzip-member"):
            with self.subTest(raw_content=raw_content[-12:]):
                response = HttpResponse(
                    status_code=200,
                    url="https://example.test/corrupt-gzip",
                    headers={"Content-Encoding": "gzip"},
                    raw_content=raw_content,
                    decode_content=True,
                )
                with self.assertRaises(HttpContentDecodingError):
                    _ = response.content

    async def test_raw_deflate_detection_tolerates_one_byte_source_chunks(self) -> None:
        """Legacy raw deflate remains decodable regardless of network chunking."""

        content = b"oldman-response-" * 200
        compressed = zlib.compress(content, wbits=-zlib.MAX_WBITS)

        async def iter_raw() -> AsyncIterator[bytes]:
            """Expose the compressed representation one byte at a time."""

            for value in compressed:
                yield bytes((value,))

        async def close() -> None:
            """Provide the no-op close required by the stream contract."""

        response = HttpStreamResponse(
            status_code=200,
            url="https://example.test/raw-deflate",
            headers={"Content-Encoding": "deflate"},
            iter_raw=iter_raw,
            close=close,
            decode_content=True,
        )

        self.assertEqual(content, await response.aread())

    async def test_cancelled_client_close_keeps_backend_available_for_retry(self) -> None:
        """Cancellation must not discard a backend whose resources may still be open."""

        class BlockingBackend:
            """Simulate a backend whose first close attempt is cancelled."""

            def __init__(self) -> None:
                """Initialize close-attempt state."""

                self.close_started = asyncio.Event()
                self.close_attempts = 0

            async def close_client(self) -> None:
                """Block the first close and let a later retry complete."""

                self.close_attempts += 1
                if self.close_attempts == 1:
                    self.close_started.set()
                    await asyncio.Event().wait()

        client = MultiHttpClient(ClientType.HTTPX, retry_count=0)
        backend = BlockingBackend()
        client._impl = backend  # type: ignore[assignment]

        close_task = asyncio.create_task(client.close_client())
        await backend.close_started.wait()
        close_task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await close_task

        self.assertIs(backend, client._impl)
        await client.close_client()
        self.assertIsNone(client._impl)
        self.assertEqual(2, backend.close_attempts)

    async def test_reset_reports_backend_failure_and_propagates_cancellation(self) -> None:
        """A failed or cancelled backend reset cannot be reported as successful."""

        class ResetBackend:
            """Provide deterministic failure and cancellation reset modes."""

            def __init__(self, exception: BaseException) -> None:
                """Store the exception raised by the next reset."""

                self.exception = exception

            async def reset_client(self) -> bool:
                """Raise the configured reset outcome."""

                raise self.exception

        class DeclinedResetBackend:
            """Report a reset that did not complete without raising."""

            async def reset_client(self) -> bool:
                """Return the backend interface's explicit failure result."""

                return False

        failed_client = MultiHttpClient(ClientType.HTTPX, retry_count=0)
        failed_client._impl = ResetBackend(RuntimeError("reset failed"))  # type: ignore[assignment]
        failed_client.last_client_reset = 0
        before_failure = time.time()
        self.assertFalse(await failed_client.reset_client())
        self.assertGreaterEqual(failed_client.last_client_reset, before_failure)
        failed_client._impl = None

        declined_client = MultiHttpClient(ClientType.HTTPX, retry_count=0)
        declined_client._impl = DeclinedResetBackend()  # type: ignore[assignment]
        declined_client.last_client_reset = 0
        before_decline = time.time()
        self.assertFalse(await declined_client.reset_client())
        self.assertGreaterEqual(declined_client.last_client_reset, before_decline)
        declined_client._impl = None

        cancelled_client = MultiHttpClient(ClientType.HTTPX, retry_count=0)
        cancelled_client._impl = ResetBackend(asyncio.CancelledError())  # type: ignore[assignment]
        cancelled_client.last_client_reset = 0
        with self.assertRaises(asyncio.CancelledError):
            await cancelled_client.reset_client()
        cancelled_client._impl = None

    async def test_request_logs_redact_secrets_without_hiding_status_context(self) -> None:
        """Retry logs retain status and location while omitting request secrets."""

        class ErrorBackend:
            """Return one deterministic response containing sensitive metadata."""

            async def request(self, method: HttpMethod, url: str, **kwargs: object) -> HttpResponse:
                """Return an error without inspecting caller headers."""

                del method, kwargs
                return HttpResponse(
                    status_code=500,
                    url=url,
                    headers={"X-Secret": "response-header-secret"},
                    raw_content=b"response-body-secret",
                )

        client = MultiHttpClient(
            ClientType.HTTPX,
            retry_count=0,
            proxy_url="http://proxy-user:proxy-password@proxy.test:8080/private?proxy-token=secret",
        )
        client._impl = ErrorBackend()  # type: ignore[assignment]
        with self.assertLogs("default", level="WARNING") as captured:
            response = await client.get(
                "https://url-user:url-password@example.test/path?query-token=secret#fragment-secret",
                headers={
                    "Authorization": "Bearer authorization-secret",
                    "Cookie": "session=cookie-secret",
                },
            )
        client._impl = None

        output = "\n".join(captured.output)
        self.assertEqual(500, response.status_code)
        self.assertIn("https://example.test/path", output)
        self.assertIn("http://proxy.test:8080", output)
        self.assertIn("status 500, retries exhausted", output)
        for secret in (
            "url-user",
            "url-password",
            "query-token",
            "fragment-secret",
            "proxy-user",
            "proxy-password",
            "proxy-token",
            "authorization-secret",
            "cookie-secret",
            "response-header-secret",
            "response-body-secret",
        ):
            self.assertNotIn(secret, output)

    async def test_only_exhausted_retries_warn_about_a_returned_status(self) -> None:
        """A status the caller does not retry is an ordinary answer; running out of retries is not."""

        class StatusBackend:
            """Answer every request with one fixed status."""

            def __init__(self, status_code: int) -> None:
                self.status_code = status_code

            async def request(self, method: HttpMethod, url: str, **kwargs: object) -> HttpResponse:
                """Return the fixed status without a body."""

                del method, kwargs
                return HttpResponse(status_code=self.status_code, url=url, headers={}, raw_content=b"")

        client = MultiHttpClient(ClientType.HTTPX, retry_count=1, retry_backoff_factor=0)
        cases = (
            # (status, per-request options, expected (level, message fragment) records)
            (404, {}, [("DEBUG", "status 404, not retried")]),
            (503, {"no_retry_statuses": [503]}, [("DEBUG", "status 503, not retried")]),
            (
                500,
                {},
                [
                    ("WARNING", "500"),
                    ("DEBUG", "Retrying request 1/1"),
                    ("WARNING", "status 500, retries exhausted (2/2 attempts)"),
                ],
            ),
        )
        for status, options, expected in cases:
            with self.subTest(status=status, options=options):
                client._impl = StatusBackend(status)  # type: ignore[assignment]
                with self.assertLogs("default", level="DEBUG") as captured:
                    response = await client.get("https://example.test/manifest.m3u8", **options)
                self.assertEqual(status, response.status_code)
                records = [(record.levelname, record.getMessage()) for record in captured.records]
                self.assertEqual(len(expected), len(records), records)
                for (level, fragment), (actual_level, message) in zip(expected, records, strict=True):
                    self.assertEqual(level, actual_level, records)
                    self.assertIn(fragment, message)
        client._impl = None

    async def test_aiohttp_native_jar_preserves_stdlib_cookie_scope(self) -> None:
        """The aiohttp seed adapter retains host, domain, path, and secure rules."""

        from aiohttp import CookieJar as AiohttpCookieJar
        from yarl import URL

        from oldman.contrib.http.backends.aiohttp import _to_aiohttp_cookie_jar

        cookies = CookieJar()
        cookies.set_cookie(
            scoped_cookie(
                "host",
                "/",
                name="host-only",
                domain="example.test",
            )
        )
        cookies.set_cookie(
            scoped_cookie(
                "domain",
                "/",
                name="domain-wide",
                domain=".example.test",
                domain_specified=True,
            )
        )
        cookies.set_cookie(
            scoped_cookie(
                "secure",
                "/",
                name="secure-only",
                domain=".example.test",
                domain_specified=True,
                secure=True,
            )
        )
        cookies.set_cookie(
            scoped_cookie(
                "inside",
                "/inside",
                name="path-only",
                domain="example.test",
            )
        )
        native = _to_aiohttp_cookie_jar(cookies)
        self.assertIs(AiohttpCookieJar, type(native))

        exact = native.filter_cookies(URL("http://example.test/inside/page"))
        outside = native.filter_cookies(URL("http://example.test/outside"))
        subdomain = native.filter_cookies(URL("http://sub.example.test/"))
        secure_subdomain = native.filter_cookies(URL("https://sub.example.test/"))

        self.assertEqual(
            {"domain-wide": "domain", "host-only": "host", "path-only": "inside"},
            {name: morsel.value for name, morsel in exact.items()},
        )
        self.assertEqual(
            {"domain-wide": "domain", "host-only": "host"},
            {name: morsel.value for name, morsel in outside.items()},
        )
        self.assertEqual(
            {"domain-wide": "domain"},
            {name: morsel.value for name, morsel in subdomain.items()},
        )
        self.assertEqual(
            {"domain-wide": "domain", "secure-only": "secure"},
            {name: morsel.value for name, morsel in secure_subdomain.items()},
        )

    async def test_aiohttp_export_keeps_a_domainless_cookie_unspecified(self) -> None:
        """Export cannot invent a Domain attribute for a shared stdlib cookie."""

        from oldman.contrib.http.backends.aiohttp import _export_cookie_jar, _to_aiohttp_cookie_jar

        cookies = CookieJar()
        cookies.set_cookie(scoped_cookie("shared", "/", domain=""))
        native = _to_aiohttp_cookie_jar(cookies)
        exported = CookieJar()
        _export_cookie_jar(native, exported)

        [cookie] = list(exported)
        self.assertEqual("", cookie.domain)
        self.assertFalse(cookie.domain_specified)
        self.assertFalse(cookie.domain_initial_dot)

    async def test_aiohttp_export_keeps_a_host_only_cookie_off_subdomains(self) -> None:
        """A cookie set without Domain stays host-only; one of the same name with Domain on another path does not.

        aiohttp 3.14.4 起 host_only_cookies 的键多了路径。键对不上时不报错，只会把每个 Cookie 都导出成对子域名有效。
        """

        from yarl import URL

        from oldman.contrib.http.backends.aiohttp import _export_cookie_jar, _to_aiohttp_cookie_jar

        native = _to_aiohttp_cookie_jar(None)
        native.update_cookies(SimpleCookie("sid=host; Path=/"), URL("https://example.test/"))
        native.update_cookies(SimpleCookie("sid=wide; Path=/app; Domain=example.test"), URL("https://example.test/app"))
        exported = CookieJar()
        _export_cookie_jar(native, exported)

        self.assertEqual(
            {("host", "example.test", False), ("wide", ".example.test", True)},
            {(cookie.value, cookie.domain, cookie.domain_specified) for cookie in exported},
        )


class HttpBackendMatrixTest(unittest.IsolatedAsyncioTestCase):
    """Run the same public contract against all three real backend libraries."""

    async def asyncSetUp(self) -> None:
        """Start a real local HTTP server for backend-independent assertions."""

        app = web.Application()
        app.router.add_get("/json", self._json_response)
        app.router.add_get("/redirect", self._redirect_response)
        app.router.add_get("/cookies", self._cookie_response)
        app.router.add_get("/echo-cookie", self._echo_cookie_response)
        app.router.add_get("/nested/echo-cookie", self._echo_cookie_response)
        app.router.add_get("/nested/redirect-root", self._redirect_root_response)
        app.router.add_get("/redirect-nested", self._redirect_nested_response)
        app.router.add_get("/redirect-set-cookie", self._redirect_set_cookie_response)
        app.router.add_get("/delete-cookie", self._delete_cookie_response)
        app.router.add_get("/redirect-delete-cookie", self._redirect_delete_cookie_response)
        app.router.add_get("/retry-cookie", self._retry_cookie_response)
        app.router.add_get("/encoded", self._encoded_response)
        app.router.add_get("/accept-encoding", self._accept_encoding_response)
        app.router.add_get("/client-headers", self._client_headers_response)
        app.router.add_get("/deflate", self._deflate_response)
        app.router.add_get("/stream", self._stream_response)
        app.router.add_get("/success-stream", self._success_stream_response)
        app.router.add_post("/post-retry", self._post_retry_response)
        app.router.add_get("/disconnect-once", self._disconnect_once_response)
        app.router.add_get("/cookie-disconnect-once", self._cookie_disconnect_once_response)
        app.router.add_get("/etag-disconnect", self._etag_disconnect_response)
        app.router.add_get("/stale-etag-disconnect", self._stale_etag_disconnect_response)
        app.router.add_get("/short-range", self._short_range_response)
        app.router.add_get("/unsolicited-partial", self._unsolicited_partial_response)
        app.router.add_get("/unsolicited-partial-no-range", self._unsolicited_partial_without_range_response)
        app.router.add_get("/overlong-range", self._overlong_range_response)
        app.router.add_get("/live-disconnect", self._live_disconnect_response)
        app.router.add_get("/live-error-after-disconnect", self._live_error_after_disconnect_response)
        app.router.add_get("/bounded-disconnect-once", self._bounded_disconnect_once_response)
        app.router.add_get("/suffix-disconnect-once", self._suffix_disconnect_once_response)
        app.router.add_get("/wrong-suffix", self._wrong_suffix_response)
        app.router.add_get("/ignore-resume", self._ignore_resume_response)
        app.router.add_get("/mismatch-resume", self._mismatch_resume_response)
        app.router.add_get("/changed-total-resume", self._changed_total_resume_response)
        app.router.add_get("/slow-stream", self._slow_stream_response)
        app.router.add_get("/missing", self._missing_response)
        self.disconnect_attempts = 0
        self.reconnect_cookie_headers: list[str] = []
        self.etag_requests: list[tuple[str | None, str | None]] = []
        self.stale_etag_requests: list[tuple[str | None, str | None]] = []
        self.retry_cookie_headers: list[str] = []
        self.success_stream_attempts = 0
        self.post_retry_attempts = 0
        self.short_ranges: list[str | None] = []
        self.unsolicited_ranges: list[str | None] = []
        self.live_headers: list[tuple[str | None, str | None]] = []
        self.live_error_attempts = 0
        self.bounded_ranges: list[str | None] = []
        self.suffix_ranges: list[str | None] = []
        self.ignore_resume_attempts = 0
        self.slow_stream_release = asyncio.Event()
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await self.site.start()
        assert self.site._server is not None
        server = cast(asyncio.Server, self.site._server)
        port = server.sockets[0].getsockname()[1]
        self.base_url = f"http://127.0.0.1:{port}"

    async def asyncTearDown(self) -> None:
        """Stop the local HTTP server and release its listening socket."""

        await self.runner.cleanup()

    @staticmethod
    async def _json_response(request: web.Request) -> web.Response:
        """Return duplicate headers, a cookie, JSON, and a non-200 2xx status."""

        headers = CIMultiDict([("X-Repeated", "one"), ("X-Repeated", "two")])
        response = web.json_response(
            {"ok": True, "user_agent": request.headers.get("User-Agent")},
            status=201,
            headers=headers,
        )
        response.set_cookie("session", "abc")
        return response

    @staticmethod
    async def _cookie_response(request: web.Request) -> web.Response:
        """Return same-name cookies with different paths and attributes."""

        del request
        headers = CIMultiDict()
        headers.add("Set-Cookie", "session=root; Path=/; HttpOnly; Partitioned")
        headers.add("Set-Cookie", "session=nested; Path=/nested; SameSite=Lax; Priority=High")
        return web.Response(status=200, text="cookies", headers=headers)

    @staticmethod
    async def _redirect_response(request: web.Request) -> web.StreamResponse:
        """Redirect to the common JSON endpoint."""

        del request
        raise web.HTTPFound(location="/json")

    @staticmethod
    async def _redirect_root_response(request: web.Request) -> web.StreamResponse:
        """Redirect from a nested path to the cookie echo at the root."""

        del request
        raise web.HTTPFound(location="/echo-cookie")

    @staticmethod
    async def _redirect_nested_response(request: web.Request) -> web.StreamResponse:
        """Redirect from the root to the nested cookie echo endpoint."""

        del request
        raise web.HTTPFound(location="/nested/echo-cookie")

    @staticmethod
    async def _redirect_set_cookie_response(request: web.Request) -> web.StreamResponse:
        """Set a cookie on an intermediate response before redirecting."""

        del request
        response = web.HTTPFound(location="/echo-cookie")
        response.set_cookie("redirected", "yes", path="/")
        raise response

    @staticmethod
    async def _delete_cookie_response(request: web.Request) -> web.Response:
        """Expire an existing persistent cookie on the final response."""

        del request
        response = web.Response(status=200, text="deleted")
        response.del_cookie("session", path="/")
        return response

    @staticmethod
    async def _redirect_delete_cookie_response(request: web.Request) -> web.StreamResponse:
        """Expire a cookie before redirecting to an endpoint that echoes cookies."""

        del request
        response = web.HTTPFound(location="/echo-cookie")
        response.del_cookie("session", path="/")
        raise response

    async def _retry_cookie_response(self, request: web.Request) -> web.Response:
        """Set a session cookie on an error response and echo the retry request."""

        cookie_header = request.headers.get("Cookie", "")
        self.retry_cookie_headers.append(cookie_header)
        if len(self.retry_cookie_headers) == 1:
            response = web.Response(status=500, text="retry")
            response.set_cookie("retry", "server", path="/")
            return response
        return web.Response(status=200, text=cookie_header)

    @staticmethod
    async def _client_headers_response(request: web.Request) -> web.Response:
        """Answer with the User-Agent and Accept-Encoding the client sent, one per line."""

        return web.Response(status=200, text=f"{request.headers.get('User-Agent', '')}\n{request.headers.get('Accept-Encoding', '')}")

    @staticmethod
    async def _accept_encoding_response(request: web.Request) -> web.Response:
        """Answer with the Accept-Encoding the client sent, br-compressed whenever br was offered."""

        offered = request.headers.get("Accept-Encoding", "")
        if "br" in offered:
            return web.Response(status=200, body=brotli.compress(offered.encode()), headers={"Content-Encoding": "br"})
        return web.Response(status=200, text=offered)

    @staticmethod
    async def _encoded_response(request: web.Request) -> web.Response:
        """Return a gzip entity regardless of the request's advertised encodings."""

        del request
        return web.Response(
            status=200,
            body=gzip.compress(STREAM_BODY, mtime=0),
            headers={
                "Content-Encoding": "gzip",
                "Content-Type": "text/plain; charset=utf-8",
            },
        )

    @staticmethod
    async def _deflate_response(request: web.Request) -> web.Response:
        """Return an RFC-compliant zlib-wrapped deflate entity."""

        del request
        return web.Response(
            status=200,
            body=zlib.compress(STREAM_BODY),
            headers={
                "Content-Encoding": "deflate",
                "Content-Type": "text/plain; charset=utf-8",
            },
        )

    @staticmethod
    async def _echo_cookie_response(request: web.Request) -> web.Response:
        """Return the exact Cookie header selected for this request path."""

        return web.Response(status=200, text=request.headers.get("Cookie", ""))

    @staticmethod
    async def _stream_response(request: web.Request) -> web.StreamResponse:
        """Write a UTF-8 body using deliberately awkward native chunks."""

        response = web.StreamResponse(
            status=200,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Type": "text/plain; charset=utf-8",
            },
        )
        await response.prepare(request)
        for chunk in (STREAM_BODY[:2], STREAM_BODY[2:7], STREAM_BODY[7:13], STREAM_BODY[13:]):
            await response.write(chunk)
        await response.write_eof()
        return response

    async def _success_stream_response(self, request: web.Request) -> web.Response:
        """Return a legal non-200 success status and count transport attempts."""

        del request
        self.success_stream_attempts += 1
        return web.Response(status=201, body=b"created")

    async def _post_retry_response(self, request: web.Request) -> web.Response:
        """Fail one POST before succeeding to preserve the established retry contract."""

        del request
        self.post_retry_attempts += 1
        if self.post_retry_attempts == 1:
            return web.Response(status=500, text="retry")
        return web.Response(status=201, text="created")

    @staticmethod
    async def _missing_response(request: web.Request) -> web.Response:
        """Return a stable HTTP error response."""

        del request
        return web.Response(status=404, text="missing")

    async def _disconnect_once_response(self, request: web.Request) -> web.StreamResponse:
        """Abort the first body so reconnect logic must issue a Range request."""

        range_header = request.headers.get("Range")
        if range_header:
            start = int(range_header.removeprefix("bytes=").split("-", 1)[0])
            return web.Response(
                status=206,
                body=RANGE_BODY[start:],
                headers={
                    "Accept-Ranges": "bytes",
                    "Content-Range": f"bytes {start}-{len(RANGE_BODY) - 1}/{len(RANGE_BODY)}",
                },
            )

        self.disconnect_attempts += 1
        response = web.StreamResponse(
            status=200,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": str(len(RANGE_BODY)),
            },
        )
        await response.prepare(request)
        await response.write(RANGE_BODY[:7])
        assert request.transport is not None
        request.transport.close()
        return response

    async def _cookie_disconnect_once_response(self, request: web.Request) -> web.StreamResponse:
        """Set a persistent cookie before forcing one real reconnect."""

        self.reconnect_cookie_headers.append(request.headers.get("Cookie", ""))
        range_header = request.headers.get("Range")
        if range_header:
            start = int(range_header.removeprefix("bytes=").split("-", 1)[0])
            return web.Response(
                status=206,
                body=RANGE_BODY[start:],
                headers={
                    "Accept-Ranges": "bytes",
                    "Content-Range": f"bytes {start}-{len(RANGE_BODY) - 1}/{len(RANGE_BODY)}",
                },
            )

        response = web.StreamResponse(
            status=200,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": str(len(RANGE_BODY)),
                "Set-Cookie": "session=server; Path=/",
            },
        )
        await response.prepare(request)
        await response.write(RANGE_BODY[:7])
        assert request.transport is not None
        request.transport.close()
        return response

    async def _etag_disconnect_response(self, request: web.Request) -> web.StreamResponse:
        """Resume onto another CDN node: the same bytes under a different strong ETag."""

        range_header = request.headers.get("Range")
        self.etag_requests.append((range_header, request.headers.get("If-Range")))
        if range_header:
            start = int(range_header.removeprefix("bytes=").split("-", 1)[0])
            return web.Response(
                status=206,
                body=RANGE_BODY[start:],
                headers={
                    "Content-Range": f"bytes {start}-{len(RANGE_BODY) - 1}/{len(RANGE_BODY)}",
                    "ETag": '"version-2"',
                },
            )

        response = web.StreamResponse(
            status=200,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": str(len(RANGE_BODY)),
                "ETag": '"version-1"',
            },
        )
        await response.prepare(request)
        await response.write(RANGE_BODY[:6])
        assert request.transport is not None
        request.transport.close()
        return response

    async def _stale_etag_disconnect_response(self, request: web.Request) -> web.StreamResponse:
        """Retry an error response before interrupting a successful untagged body."""

        range_header = request.headers.get("Range")
        self.stale_etag_requests.append((range_header, request.headers.get("If-Range")))
        if len(self.stale_etag_requests) == 1:
            return web.Response(status=500, text="retry", headers={"ETag": '"error-page"'})
        if range_header:
            start = int(range_header.removeprefix("bytes=").split("-", 1)[0])
            return web.Response(
                status=206,
                body=RANGE_BODY[start:],
                headers={"Content-Range": f"bytes {start}-{len(RANGE_BODY) - 1}/{len(RANGE_BODY)}"},
            )

        response = web.StreamResponse(
            status=200,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": str(len(RANGE_BODY)),
            },
        )
        await response.prepare(request)
        await response.write(RANGE_BODY[:5])
        assert request.transport is not None
        request.transport.close()
        return response

    async def _short_range_response(self, request: web.Request) -> web.Response:
        """End one 206 body cleanly before its declared Content-Range is complete."""

        range_header = request.headers.get("Range")
        self.short_ranges.append(range_header)
        if len(self.short_ranges) == 1:
            return web.Response(
                status=206,
                body=RANGE_BODY[:10],
                headers={"Content-Range": f"bytes 0-{len(RANGE_BODY) - 1}/{len(RANGE_BODY)}"},
            )

        assert range_header is not None
        start = int(range_header.removeprefix("bytes=").split("-", 1)[0])
        return web.Response(
            status=206,
            body=RANGE_BODY[start:],
            headers={"Content-Range": f"bytes {start}-{len(RANGE_BODY) - 1}/{len(RANGE_BODY)}"},
        )

    async def _unsolicited_partial_response(self, request: web.Request) -> web.StreamResponse:
        """Return and interrupt a valid 206 even though the caller sent no Range."""

        range_header = request.headers.get("Range")
        self.unsolicited_ranges.append(range_header)
        if range_header:
            start_text, end_text = range_header.removeprefix("bytes=").split("-", 1)
            start = int(start_text)
            end = int(end_text)
            return web.Response(
                status=206,
                body=RANGE_BODY[start : end + 1],
                headers={"Content-Range": f"bytes {start}-{end}/{len(RANGE_BODY)}"},
            )

        response = web.StreamResponse(
            status=206,
            headers={
                "Content-Length": "6",
                "Content-Range": f"bytes 10-15/{len(RANGE_BODY)}",
            },
        )
        await response.prepare(request)
        await response.write(RANGE_BODY[10:13])
        assert request.transport is not None
        request.transport.close()
        return response

    @staticmethod
    async def _unsolicited_partial_without_range_response(request: web.Request) -> web.Response:
        """Allow a complete unsolicited 206 whose origin omitted Content-Range."""

        del request
        return web.Response(status=206, body=b"partial")

    @staticmethod
    async def _overlong_range_response(request: web.Request) -> web.Response:
        """Send more bytes than the bounded Content-Range declares."""

        del request
        return web.Response(
            status=206,
            body=RANGE_BODY[:11],
            headers={"Content-Range": f"bytes 0-9/{len(RANGE_BODY)}"},
        )

    async def _live_disconnect_response(self, request: web.Request) -> web.StreamResponse:
        """Drop one live connection and provide a fresh stream on reconnect."""

        self.live_headers.append((request.headers.get("Range"), request.headers.get("If-Range")))
        if len(self.live_headers) > 1:
            return web.Response(status=200, body=b"second", headers={"ETag": '"live-2"'})

        response = web.StreamResponse(
            status=200,
            headers={"Content-Length": "10", "ETag": '"live-1"'},
        )
        await response.prepare(request)
        await response.write(b"first")
        assert request.transport is not None
        request.transport.close()
        return response

    async def _live_error_after_disconnect_response(self, request: web.Request) -> web.StreamResponse:
        """Drop one live body, then return only error pages on reconnect."""

        self.live_error_attempts += 1
        if self.live_error_attempts > 1:
            return web.Response(status=500, body=b"error-page")

        response = web.StreamResponse(status=200, headers={"Content-Length": "10"})
        await response.prepare(request)
        await response.write(b"part")
        assert request.transport is not None
        request.transport.close()
        return response

    async def _bounded_disconnect_once_response(self, request: web.Request) -> web.StreamResponse:
        """Disconnect a bounded range once and record the resumed range."""

        range_header = request.headers.get("Range")
        self.bounded_ranges.append(range_header)
        if len(self.bounded_ranges) > 1:
            assert range_header is not None
            start_text, end_text = range_header.removeprefix("bytes=").split("-", 1)
            start = int(start_text)
            end = int(end_text)
            return web.Response(
                status=206,
                body=RANGE_BODY[start : end + 1],
                headers={
                    "Accept-Ranges": "bytes",
                    "Content-Range": f"bytes {start}-{end}/{len(RANGE_BODY)}",
                },
            )

        response = web.StreamResponse(
            status=206,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": "8",
                "Content-Range": f"bytes 5-12/{len(RANGE_BODY)}",
            },
        )
        await response.prepare(request)
        await response.write(RANGE_BODY[5:8])
        assert request.transport is not None
        request.transport.close()
        return response

    async def _ignore_resume_response(self, request: web.Request) -> web.StreamResponse:
        """Ignore a resumed Range and resend everything: the client skips what it delivered (same length)."""

        range_header = request.headers.get("Range")
        if range_header:
            return web.Response(status=200, body=RANGE_BODY)

        self.ignore_resume_attempts += 1
        response = web.StreamResponse(
            status=200,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": str(len(RANGE_BODY)),
            },
        )
        await response.prepare(request)
        await response.write(RANGE_BODY[:7])
        assert request.transport is not None
        request.transport.close()
        return response

    async def _suffix_disconnect_once_response(self, request: web.Request) -> web.StreamResponse:
        """Resolve a suffix range once, then resume it by absolute offset."""

        range_header = request.headers.get("Range")
        self.suffix_ranges.append(range_header)
        if len(self.suffix_ranges) > 1:
            assert range_header is not None
            start = int(range_header.removeprefix("bytes=").split("-", 1)[0])
            return web.Response(
                status=206,
                body=RANGE_BODY[start:],
                headers={
                    "Content-Range": f"bytes {start}-{len(RANGE_BODY) - 1}/{len(RANGE_BODY)}",
                },
            )

        start = len(RANGE_BODY) - 8
        response = web.StreamResponse(
            status=206,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": "8",
                "Content-Range": f"bytes {start}-{len(RANGE_BODY) - 1}/{len(RANGE_BODY)}",
            },
        )
        await response.prepare(request)
        await response.write(RANGE_BODY[start : start + 3])
        assert request.transport is not None
        request.transport.close()
        return response

    async def _mismatch_resume_response(self, request: web.Request) -> web.StreamResponse:
        """Return a 206 whose Content-Range starts at the wrong byte."""

        range_header = request.headers.get("Range")
        if range_header:
            requested_start = int(range_header.removeprefix("bytes=").split("-", 1)[0])
            wrong_start = requested_start + 1
            return web.Response(
                status=206,
                body=RANGE_BODY[wrong_start:],
                headers={
                    "Content-Range": f"bytes {wrong_start}-{len(RANGE_BODY) - 1}/{len(RANGE_BODY)}",
                },
            )

        response = web.StreamResponse(
            status=200,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": str(len(RANGE_BODY)),
            },
        )
        await response.prepare(request)
        await response.write(RANGE_BODY[:7])
        assert request.transport is not None
        request.transport.close()
        return response

    async def _changed_total_resume_response(self, request: web.Request) -> web.StreamResponse:
        """Change the advertised resource length between the initial response and resume."""

        range_header = request.headers.get("Range")
        if range_header:
            requested_start = int(range_header.removeprefix("bytes=").split("-", 1)[0])
            changed_body = RANGE_BODY + b"!"
            return web.Response(
                status=206,
                body=changed_body[requested_start:],
                headers={
                    "Content-Range": f"bytes {requested_start}-{len(changed_body) - 1}/{len(changed_body)}",
                },
            )

        response = web.StreamResponse(
            status=200,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": str(len(RANGE_BODY)),
            },
        )
        await response.prepare(request)
        await response.write(RANGE_BODY[:7])
        assert request.transport is not None
        request.transport.close()
        return response

    @staticmethod
    async def _wrong_suffix_response(request: web.Request) -> web.Response:
        """Return more bytes than the requested suffix so the client must reject it."""

        del request
        start = len(RANGE_BODY) - 9
        return web.Response(
            status=206,
            body=RANGE_BODY[start:],
            headers={
                "Content-Range": f"bytes {start}-{len(RANGE_BODY) - 1}/{len(RANGE_BODY)}",
            },
        )

    async def _slow_stream_response(self, request: web.Request) -> web.StreamResponse:
        """Keep a curl stream open after its first chunk until the test releases it."""

        response = web.StreamResponse(status=200, headers={"Content-Type": "application/octet-stream"})
        await response.prepare(request)
        await response.write(b"first")
        await self.slow_stream_release.wait()
        try:
            await response.write(b"last")
            await response.write_eof()
        except (ConnectionError, RuntimeError):
            pass
        return response

    async def test_all_backends_return_the_same_response_contract(self) -> None:
        """Normal, stream, reconnect, and status APIs stay backend-neutral."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                client = MultiHttpClient(
                    client_type,
                    max_connections=5,
                    user_agent="Oldman-Test/1",
                    retry_count=0,
                )
                await client.init_client()
                try:
                    response = await client.get(f"{self.base_url}/json")
                    self.assertIs(type(response), HttpResponse)
                    self.assertEqual(201, response.status_code)
                    self.assertTrue(response.is_success)
                    self.assertEqual(
                        {"ok": True, "user_agent": "Oldman-Test/1"},
                        response.json(),
                    )
                    self.assertEqual(["one", "two"], response.headers.get_list("x-repeated"))
                    self.assertEqual(
                        {("session", "/", "abc")},
                        {(cookie.name, cookie.path, cookie.value) for cookie in response.cookies},
                    )
                    self.assertTrue(response.http_version.startswith("HTTP/"))
                    self.assertFalse(hasattr(response, "history"))

                    redirected = await client.get(f"{self.base_url}/redirect")
                    self.assertEqual(f"{self.base_url}/json", redirected.url)

                    missing = await client.get(f"{self.base_url}/missing")
                    with self.assertRaises(HttpStatusError):
                        missing.raise_for_status()

                    async with client.stream(HttpMethod.GET, f"{self.base_url}/stream") as stream:
                        self.assertIs(type(stream), HttpStreamResponse)
                        chunks = [chunk async for chunk in stream.aiter_raw(3)]
                        self.assertEqual(STREAM_BODY, b"".join(chunks))
                        self.assertTrue(all(0 < len(chunk) <= 3 for chunk in chunks))
                    self.assertTrue(stream.closed)

                    async with client.stream(HttpMethod.GET, f"{self.base_url}/stream") as stream:
                        lines = [line async for line in stream.aiter_lines(2)]
                        self.assertEqual(["第一行", "second", "末行"], lines)

                    async with client.reconnect_stream(HttpMethod.GET, f"{self.base_url}/stream") as stream:
                        body = b"".join([chunk async for chunk in stream.aiter_bytes(4)])
                        self.assertEqual(STREAM_BODY, body)
                finally:
                    await client.close_client()

    async def test_all_backends_accept_every_legal_stream_success_status_once(self) -> None:
        """A non-200 2xx stream must not consume the retry budget."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                self.success_stream_attempts = 0
                client = MultiHttpClient(
                    client_type,
                    retry_count=2,
                    retry_backoff_factor=0,
                )
                await client.init_client()
                try:
                    async with client.stream(
                        HttpMethod.GET,
                        f"{self.base_url}/success-stream",
                    ) as stream:
                        body = await stream.raw_content()
                        self.assertEqual(201, stream.status_code)
                    self.assertEqual(1, self.success_stream_attempts)

                    self.success_stream_attempts = 0
                    async with client.reconnect_stream(
                        HttpMethod.GET,
                        f"{self.base_url}/success-stream",
                    ) as reconnecting:
                        reconnect_body = b"".join([chunk async for chunk in reconnecting.aiter_bytes(4)])
                        self.assertEqual(201, reconnecting.status_code)
                finally:
                    await client.close_client()

                self.assertEqual(b"created", body)
                self.assertEqual(b"created", reconnect_body)
                self.assertEqual(1, self.success_stream_attempts)

    async def test_all_backends_preserve_post_status_retries(self) -> None:
        """The established retry policy continues to retry a failed POST."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                self.post_retry_attempts = 0
                client = MultiHttpClient(
                    client_type,
                    retry_count=1,
                    retry_backoff_factor=0,
                )
                await client.init_client()
                try:
                    response = await client.post(f"{self.base_url}/post-retry", json={"value": 1})
                finally:
                    await client.close_client()

                self.assertEqual(201, response.status_code)
                self.assertEqual("created", response.text)
                self.assertEqual(2, self.post_retry_attempts)

    async def test_repeated_init_keeps_the_existing_backend(self) -> None:
        """Calling init twice cannot replace a live backend and leak its session."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                client = MultiHttpClient(client_type, retry_count=0)
                await client.init_client()
                backend = client.client
                try:
                    await client.get(f"{self.base_url}/json")
                    await client.init_client()
                    self.assertIs(backend, client.client)
                finally:
                    await client.close_client()

    async def test_all_backends_export_current_cookie_state(self) -> None:
        """Explicit export exposes every backend's current cookies through the caller jar."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                cookie_jar = CookieJar()
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=0,
                    cookie_jar=cookie_jar,
                )
                await client.init_client()
                try:
                    await client.get(f"{self.base_url}/json")
                    client.export_cookies()
                finally:
                    await client.close_client()

                self.assertEqual({"session": "abc"}, {cookie.name: cookie.value for cookie in cookie_jar})

    async def test_httpx_and_curl_observe_external_cookie_jar_mutations(self) -> None:
        """Backends that use the external jar directly keep observing its mutations."""

        for client_type in (ClientType.HTTPX, ClientType.CURL_CFFI):
            with self.subTest(client_type=client_type):
                cookie_jar = CookieJar()
                cookie_jar.set_cookie(scoped_cookie("secret", "/", name="auth"))
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=0,
                    cookie_jar=cookie_jar,
                )
                await client.init_client()
                try:
                    initial = await client.get(f"{self.base_url}/echo-cookie")
                    cookie_jar.clear()
                    cleared = await client.get(f"{self.base_url}/echo-cookie")
                    cookie_jar.set_cookie(scoped_cookie("fresh", "/", name="runtime"))
                    added = await client.get(f"{self.base_url}/echo-cookie")
                    cookie_jar.clear()
                    cookie_jar.set_cookie(scoped_cookie("stream", "/", name="streaming"))
                    async with client.stream(HttpMethod.GET, f"{self.base_url}/echo-cookie") as stream:
                        streamed = await stream.raw_content()
                finally:
                    await client.close_client()

                self.assertEqual("secret", SimpleCookie(initial.text)["auth"].value)
                self.assertEqual("", cleared.text)
                self.assertEqual("fresh", SimpleCookie(added.text)["runtime"].value)
                self.assertEqual("stream", SimpleCookie(streamed.decode())["streaming"].value)

    async def test_aiohttp_external_cookie_jar_is_initial_state_not_live_state(self) -> None:
        """Mutating the import jar after session creation cannot replace native state."""

        cookie_jar = CookieJar()
        cookie_jar.set_cookie(scoped_cookie("secret", "/", name="auth"))
        client = MultiHttpClient(ClientType.AIOHTTP, retry_count=0, cookie_jar=cookie_jar)
        await client.init_client()
        try:
            initial = await client.get(f"{self.base_url}/echo-cookie")
            cookie_jar.clear()
            cookie_jar.set_cookie(scoped_cookie("fresh", "/", name="runtime"))
            unchanged = await client.get(f"{self.base_url}/echo-cookie")
        finally:
            await client.close_client()

        self.assertEqual("secret", SimpleCookie(initial.text)["auth"].value)
        unchanged_cookies = SimpleCookie(unchanged.text)
        self.assertEqual("secret", unchanged_cookies["auth"].value)
        self.assertNotIn("runtime", unchanged_cookies)

    async def test_aiohttp_scans_the_external_jar_only_when_initializing_native_state(self) -> None:
        """Ordinary requests never rescan the external initialization jar."""

        cookie_jar = IterationCountingCookieJar()
        client = MultiHttpClient(ClientType.AIOHTTP, retry_count=0, cookie_jar=cookie_jar)
        await client.init_client()
        try:
            await client.get(f"{self.base_url}/echo-cookie")
            scans_after_first_request = cookie_jar.iteration_count
            response = await client.get(f"{self.base_url}/echo-cookie")
        finally:
            await client.close_client()

        self.assertEqual("", response.text)
        self.assertEqual(0, cookie_jar.iteration_count - scans_after_first_request)

    async def test_aiohttp_native_cookie_state_survives_session_reset(self) -> None:
        """Resetting the connection-pool session cannot discard native Cookie state."""

        cookie_jar = CookieJar()
        client = MultiHttpClient(ClientType.AIOHTTP, retry_count=0, cookie_jar=cookie_jar)
        await client.init_client()
        try:
            await client.get(f"{self.base_url}/json")
            await client.client.reset_client()
            persisted = await client.get(f"{self.base_url}/echo-cookie")
            client.export_cookies()
        finally:
            await client.close_client()

        self.assertEqual("session=abc", persisted.text)
        self.assertEqual({"session": "abc"}, {cookie.name: cookie.value for cookie in cookie_jar})

    async def test_all_backends_keep_internal_cookie_state_across_session_reset(self) -> None:
        """A transport reset must not discard a client session established at runtime."""

        base_url = self.base_url.replace("127.0.0.1", "localhost")
        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                client = MultiHttpClient(client_type, retry_count=0)
                await client.init_client()
                try:
                    await client.get(f"{base_url}/json")
                    await client.client.reset_client()
                    persisted = await client.get(f"{base_url}/echo-cookie")
                finally:
                    await client.close_client()

                self.assertEqual("session=abc", persisted.text)

    async def test_aiohttp_sends_a_stdlib_cookie_without_a_value(self) -> None:
        """A no-value stdlib cookie is transported as an empty aiohttp value."""

        cookie_jar = CookieJar()
        cookie_jar.set_cookie(scoped_cookie(None, "/", name="flag"))
        client = MultiHttpClient(ClientType.AIOHTTP, retry_count=0, cookie_jar=cookie_jar)
        await client.init_client()
        try:
            response = await client.get(f"{self.base_url}/echo-cookie")
        finally:
            await client.close_client()

        self.assertEqual("", SimpleCookie(response.text)["flag"].value)

    async def test_all_backends_reselect_scoped_cookies_after_redirects(self) -> None:
        """Redirect targets must receive cookies selected for their own path."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                cookie_jar = CookieJar()
                cookie_jar.set_cookie(scoped_cookie("root", "/"))
                cookie_jar.set_cookie(scoped_cookie("nested", "/nested"))
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=0,
                    cookie_jar=cookie_jar,
                )
                await client.init_client()
                try:
                    root = await client.get(f"{self.base_url}/nested/redirect-root")
                    nested = await client.get(f"{self.base_url}/redirect-nested")
                finally:
                    await client.close_client()

                self.assertEqual("session=root", root.text)
                if client_type == ClientType.AIOHTTP:
                    self.assertEqual("session=nested", nested.text)
                else:
                    self.assertEqual("session=nested; session=root", nested.text)

    async def test_all_backends_store_cookies_from_redirect_responses(self) -> None:
        """The canonical jar includes cookies received before the final response."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                cookie_jar = CookieJar()
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=0,
                    cookie_jar=cookie_jar,
                )
                await client.init_client()
                try:
                    response = await client.get(f"{self.base_url}/redirect-set-cookie")
                    client.export_cookies()
                finally:
                    await client.close_client()

                self.assertEqual("redirected=yes", response.text)
                self.assertEqual({"redirected": "yes"}, {cookie.name: cookie.value for cookie in cookie_jar})

    async def test_all_backends_apply_cookie_deletion_on_final_and_redirect_responses(self) -> None:
        """Expired Set-Cookie fields must remove canonical cookies on every hop."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type, response="final"):
                cookie_jar = CookieJar()
                cookie_jar.set_cookie(scoped_cookie("old", "/"))
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=0,
                    cookie_jar=cookie_jar,
                )
                await client.init_client()
                try:
                    await client.get(f"{self.base_url}/delete-cookie")
                    client.export_cookies()
                finally:
                    await client.close_client()
                self.assertEqual([], list(cookie_jar))

            with self.subTest(client_type=client_type, response="redirect"):
                cookie_jar = CookieJar()
                cookie_jar.set_cookie(scoped_cookie("old", "/"))
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=0,
                    cookie_jar=cookie_jar,
                )
                await client.init_client()
                try:
                    response = await client.get(f"{self.base_url}/redirect-delete-cookie")
                    client.export_cookies()
                finally:
                    await client.close_client()
                self.assertEqual("", response.text)
                self.assertEqual([], list(cookie_jar))

    async def test_all_backends_keep_request_cookies_local_to_one_request(self) -> None:
        """Per-request mapping cookies are sent once without entering the session jar."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                cookie_jar = CookieJar()
                cookie_jar.set_cookie(scoped_cookie("jar", "/"))
                cookie_jar.set_cookie(scoped_cookie("kept", "/", name="persistent"))
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=0,
                    cookie_jar=cookie_jar,
                )
                await client.init_client()
                try:
                    response = await client.get(
                        f"{self.base_url}/echo-cookie",
                        cookies={"explicit": "yes"},
                    )
                    next_response = await client.get(f"{self.base_url}/echo-cookie")
                finally:
                    await client.close_client()

                cookies = SimpleCookie(response.text)
                self.assertEqual("jar", cookies["session"].value)
                self.assertEqual("kept", cookies["persistent"].value)
                self.assertEqual("yes", cookies["explicit"].value)
                next_cookies = SimpleCookie(next_response.text)
                self.assertEqual("jar", next_cookies["session"].value)
                self.assertEqual("kept", next_cookies["persistent"].value)
                self.assertNotIn("explicit", next_cookies)

    async def test_aiohttp_passes_request_cookie_mapping_through_unchanged(self) -> None:
        """The wrapper leaves request-level Cookie mapping semantics to aiohttp."""

        cookies = {"explicit": "a;b"}
        client = MultiHttpClient(ClientType.AIOHTTP, retry_count=0)
        await client.init_client()
        try:
            prepared = client.client.prepare_request_params(cookies=cookies)
            response = await client.get(f"{self.base_url}/echo-cookie", cookies=cookies)
        finally:
            await client.close_client()

        self.assertIs(cookies, prepared["cookies"])
        self.assertEqual("a;b", SimpleCookie(response.text)["explicit"].value)

    async def test_cookie_header_and_cookies_argument_are_mutually_exclusive(self) -> None:
        """Two explicit request-cookie sources must fail instead of silently dropping one."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=0,
                )
                await client.init_client()
                try:
                    for cookie_headers in (
                        {"Cookie": "manual=yes"},
                        {b"Cookie": b"manual=yes"},
                    ):
                        header_type = type(next(iter(cookie_headers)))
                        with self.subTest(header_type=header_type, entrypoint="request"):
                            with self.assertRaisesRegex(ValueError, "Cookie header"):
                                await client.get(
                                    f"{self.base_url}/echo-cookie",
                                    headers=cookie_headers,
                                    cookies={"explicit": "yes"},
                                )

                        with self.subTest(header_type=header_type, entrypoint="stream"):
                            with self.assertRaisesRegex(ValueError, "Cookie header"):
                                async with client.stream(
                                    HttpMethod.GET,
                                    f"{self.base_url}/echo-cookie",
                                    headers=cookie_headers,
                                    cookies={"explicit": "yes"},
                                ):
                                    pass

                        with self.subTest(header_type=header_type, entrypoint="reconnect_stream"):
                            with self.assertRaisesRegex(ValueError, "Cookie header"):
                                async with client.reconnect_stream(
                                    HttpMethod.GET,
                                    f"{self.base_url}/echo-cookie",
                                    headers=cookie_headers,
                                    cookies={"explicit": "yes"},
                                ):
                                    pass
                finally:
                    await client.close_client()

    async def test_manual_cookie_header_remains_user_controlled(self) -> None:
        """The wrapper must not reject a manual header or take redirect control away."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                cookie_jar = CookieJar()
                cookie_jar.set_cookie(scoped_cookie("jar", "/", name="persistent"))
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=0,
                    cookie_jar=cookie_jar,
                )
                await client.init_client()
                try:
                    direct = await client.get(
                        f"{self.base_url}/echo-cookie",
                        headers={"Cookie": 'manual="a;b"'},
                    )
                    followed = await client.get(
                        f"{self.base_url}/redirect-nested",
                        headers={"Cookie": "manual=yes"},
                        follow_redirects=True,
                    )
                    authenticated_redirect = await client.get(
                        f"{self.base_url}/redirect-set-cookie",
                        headers={"Cookie": "manual=yes"},
                        follow_redirects=True,
                    )
                    not_followed = await client.get(
                        f"{self.base_url}/redirect-nested",
                        headers={"Cookie": "manual=yes"},
                        follow_redirects=False,
                    )
                finally:
                    await client.close_client()

                self.assertEqual("a;b", SimpleCookie(direct.text)["manual"].value)
                self.assertEqual(f"{self.base_url}/nested/echo-cookie", followed.url)
                self.assertEqual("yes", SimpleCookie(authenticated_redirect.text)["redirected"].value)
                self.assertEqual(302, not_followed.status_code)
                self.assertEqual(f"{self.base_url}/redirect-nested", not_followed.url)

    async def test_browser_cookie_file_remains_persistent_across_redirects(self) -> None:
        """A loaded MozillaCookieJar stays usable and saveable as the client session jar."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type), tempfile.TemporaryDirectory() as directory:
                cookie_file = Path(directory, "cookies.txt")
                cookie_file.write_text(
                    "# Netscape HTTP Cookie File\n"
                    "127.0.0.1\tFALSE\t/\tFALSE\t2147483647\tbrowser\tsaved\n"
                    '127.0.0.1\tFALSE\t/\tFALSE\t2147483647\ttoken\t"a;b"\n',
                    encoding="utf-8",
                )
                cookie_jar = MozillaCookieJar(cookie_file)
                cookie_jar.load(ignore_discard=True, ignore_expires=True)
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=0,
                    cookie_jar=cookie_jar,
                )
                await client.init_client()
                try:
                    quoted = await client.get(
                        f"{self.base_url}/echo-cookie",
                        cookies={"explicit": "yes"},
                    )
                    redirected = await client.get(f"{self.base_url}/redirect-nested")
                    await client.get(f"{self.base_url}/json")
                    client.save_cookies()
                finally:
                    await client.close_client()

                quoted_cookies = SimpleCookie(quoted.text)
                self.assertEqual("a;b", quoted_cookies["token"].value)
                self.assertEqual("yes", quoted_cookies["explicit"].value)
                self.assertEqual("saved", SimpleCookie(redirected.text)["browser"].value)
                reloaded = MozillaCookieJar(cookie_file)
                reloaded.load(ignore_discard=True, ignore_expires=True)
                self.assertEqual(
                    {"browser": "saved", "session": "abc", "token": '"a;b"'},
                    {cookie.name: cookie.value for cookie in reloaded},
                )

    async def test_aiohttp_exports_native_cookie_state_when_saving(self) -> None:
        """Saving exports native aiohttp state before writing the external jar."""

        with tempfile.TemporaryDirectory() as directory:
            cookie_file = Path(directory, "cookies.txt")
            cookie_file.write_text(
                "# Netscape HTTP Cookie File\n"
                "127.0.0.1\tFALSE\t/\tFALSE\t2147483647\tbrowser\tsaved\n"
                "#HttpOnly_127.0.0.1\tFALSE\t/\tFALSE\t2147483647\tsecret\tprivate\n"
                ".example.test\tTRUE\t/nested\tTRUE\t2147483647\tdomain-cookie\twide\n",
                encoding="utf-8",
            )
            cookie_jar = MozillaCookieJar(cookie_file)
            cookie_jar.load(ignore_discard=True, ignore_expires=True)
            client = MultiHttpClient(
                ClientType.AIOHTTP,
                max_connections=2,
                user_agent="Oldman-Test/1",
                retry_count=0,
                cookie_jar=cookie_jar,
            )
            await client.init_client()
            try:
                await client.get(f"{self.base_url}/json")
                self.assertEqual(
                    {"browser", "domain-cookie", "secret"},
                    {cookie.name for cookie in cookie_jar},
                )
                client.save_cookies()
            finally:
                await client.close_client()

            reloaded = MozillaCookieJar(cookie_file)
            reloaded.load(ignore_discard=True, ignore_expires=True)
            self.assertEqual(
                {
                    "browser": "saved",
                    "domain-cookie": "wide",
                    "secret": "private",
                    "session": "abc",
                },
                {cookie.name: cookie.value for cookie in reloaded},
            )
            secret = next(cookie for cookie in reloaded if cookie.name == "secret")
            self.assertTrue(secret.has_nonstandard_attr(HTTP_ONLY_ATTR))
            domain_cookie = next(cookie for cookie in reloaded if cookie.name == "domain-cookie")
            self.assertEqual(".example.test", domain_cookie.domain)
            self.assertTrue(domain_cookie.domain_specified)
            self.assertTrue(domain_cookie.domain_initial_dot)
            self.assertEqual("/nested", domain_cookie.path)
            self.assertTrue(domain_cookie.secure)
            self.assertEqual(2147483647, domain_cookie.expires)

    async def test_aiohttp_can_explicitly_export_native_state_to_a_plain_cookie_jar(self) -> None:
        """A plain external CookieJar can receive native state before close."""

        cookie_jar = CookieJar()
        client = MultiHttpClient(
            ClientType.AIOHTTP,
            max_connections=2,
            user_agent="Oldman-Test/1",
            retry_count=0,
            cookie_jar=cookie_jar,
        )
        await client.init_client()
        try:
            await client.get(f"{self.base_url}/json")
            self.assertEqual([], list(cookie_jar))
            exported = client.export_cookies()
        finally:
            await client.close_client()

        self.assertIs(cookie_jar, exported)
        self.assertEqual({"session": "abc"}, {cookie.name: cookie.value for cookie in cookie_jar})

    async def test_aiohttp_exports_native_cookie_state_when_closing(self) -> None:
        """Closing the wrapper writes native state back to its external CookieJar."""

        cookie_jar = CookieJar()
        client = MultiHttpClient(
            ClientType.AIOHTTP,
            max_connections=2,
            user_agent="Oldman-Test/1",
            retry_count=0,
            cookie_jar=cookie_jar,
        )
        await client.init_client()
        try:
            await client.get(f"{self.base_url}/json")
            self.assertEqual([], list(cookie_jar))
        finally:
            await client.close_client()

        self.assertEqual({"session": "abc"}, {cookie.name: cookie.value for cookie in cookie_jar})

    async def test_request_cookiejar_must_be_configured_on_the_client(self) -> None:
        """A scoped stdlib jar is client state, not a request-level cookie mapping."""

        request_cookies = CookieJar()
        request_cookies.set_cookie(scoped_cookie("request", "/"))
        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=0,
                )
                await client.init_client()
                try:
                    with self.assertRaisesRegex(TypeError, "cookie_jar"):
                        await client.get(f"{self.base_url}/echo-cookie", cookies=request_cookies)

                    with self.assertRaisesRegex(TypeError, "cookie_jar"):
                        async with client.stream(
                            HttpMethod.GET,
                            f"{self.base_url}/echo-cookie",
                            cookies=request_cookies,
                        ):
                            pass

                    with self.assertRaisesRegex(TypeError, "cookie_jar"):
                        async with client.reconnect_stream(
                            HttpMethod.GET,
                            f"{self.base_url}/echo-cookie",
                            cookies=request_cookies,
                        ):
                            pass
                finally:
                    await client.close_client()

    async def test_client_cookiejar_does_not_leak_path_cookie_after_redirect(self) -> None:
        """Every backend must preserve a client-level CookieJar's path selection."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                cookie_jar = CookieJar()
                cookie_jar.set_cookie(scoped_cookie("nested", "/nested"))
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=0,
                    cookie_jar=cookie_jar,
                )
                await client.init_client()
                try:
                    response = await client.get(f"{self.base_url}/nested/redirect-root")
                finally:
                    await client.close_client()

                self.assertEqual("", response.text)

    async def test_request_cookies_do_not_become_session_cookies(self) -> None:
        """A per-request cookie is not retained by the selected backend session."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=0,
                )
                await client.init_client()
                try:
                    explicit = await client.get(
                        f"{self.base_url}/echo-cookie",
                        cookies={"request-only": "yes"},
                    )
                    empty = await client.get(f"{self.base_url}/echo-cookie")
                    await client.get(f"{self.base_url}/json")
                    persisted = await client.get(f"{self.base_url}/echo-cookie")
                finally:
                    await client.close_client()

                self.assertEqual("request-only=yes", explicit.text)
                self.assertEqual("", empty.text)
                if client_type == ClientType.AIOHTTP:
                    # aiohttp intentionally rejects cookies set by an IP host
                    # unless its native CookieJar is configured as unsafe.
                    self.assertEqual("", persisted.text)
                else:
                    self.assertEqual("session=abc", persisted.text)

    async def test_aiohttp_without_external_state_still_uses_its_native_cookie_jar(self) -> None:
        """Omitting cookie_jar disables persistence, not aiohttp session cookies."""

        base_url = self.base_url.replace("127.0.0.1", "localhost")
        client = MultiHttpClient(ClientType.AIOHTTP, retry_count=0)
        await client.init_client()
        try:
            await client.get(f"{base_url}/json")
            persisted = await client.get(f"{base_url}/echo-cookie")
        finally:
            await client.close_client()

        self.assertEqual("session=abc", persisted.text)

    async def test_curl_localhost_cookies_work_without_mutating_canonical_scope(self) -> None:
        """The curl adapter restores native localhost behavior in request-only state."""

        base_url = self.base_url.replace("127.0.0.1", "localhost")
        cookie_jar = CookieJar()
        client = MultiHttpClient(
            ClientType.CURL_CFFI,
            retry_count=0,
            cookie_jar=cookie_jar,
        )
        await client.init_client()
        try:
            await client.get(f"{base_url}/json")
            persisted = await client.get(f"{base_url}/echo-cookie")
            explicit = await client.get(
                f"{base_url}/echo-cookie",
                cookies={"request-only": "yes"},
            )
            after_explicit = await client.get(f"{base_url}/echo-cookie")
            manual = await client.get(
                f"{base_url}/echo-cookie",
                headers={"Cookie": "manual=yes"},
            )
        finally:
            await client.close_client()

        self.assertEqual("abc", SimpleCookie(persisted.text)["session"].value)
        explicit_cookies = SimpleCookie(explicit.text)
        self.assertEqual("abc", explicit_cookies["session"].value)
        self.assertEqual("yes", explicit_cookies["request-only"].value)
        self.assertNotIn("request-only", SimpleCookie(after_explicit.text))
        self.assertEqual("yes", SimpleCookie(manual.text)["manual"].value)
        [canonical] = list(cookie_jar)
        self.assertEqual("localhost.local", canonical.domain)
        self.assertFalse(canonical.domain_specified)

    async def test_aiohttp_custom_middleware_keeps_native_cookie_state(self) -> None:
        """A request middleware cannot bypass native Cookie updates or force live export."""

        cookie_jar = CookieJar()
        sync_states: list[bool] = []

        async def passthrough(request, handler):
            """Forward one aiohttp request without changing it."""

            response = await handler(request)
            sync_states.append(bool(cookie_jar))
            return response

        client = MultiHttpClient(
            ClientType.AIOHTTP,
            max_connections=2,
            user_agent="Oldman-Test/1",
            retry_count=0,
            cookie_jar=cookie_jar,
        )
        await client.init_client()
        try:
            await client.get(
                f"{self.base_url}/json",
                middlewares=(passthrough,),
            )
            persisted = await client.get(f"{self.base_url}/echo-cookie")
            self.assertEqual([], list(cookie_jar))
            client.export_cookies()
        finally:
            await client.close_client()

        self.assertEqual([False], sync_states)
        self.assertEqual("session=abc", persisted.text)
        self.assertEqual({"session": "abc"}, {cookie.name: cookie.value for cookie in cookie_jar})

    async def test_all_backends_reuse_user_cookies_and_session_cookies_for_retry(self) -> None:
        """A framework retry reuses user input and the backend's updated session jar."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                self.retry_cookie_headers = []
                cookie_jar = CookieJar()
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=1,
                    retry_backoff_factor=0,
                    cookie_jar=cookie_jar,
                )
                await client.init_client()
                try:
                    response = await client.get(
                        f"{self.base_url}/retry-cookie",
                        cookies={"request-only": "yes"},
                    )
                    client.export_cookies()
                finally:
                    await client.close_client()

                first = SimpleCookie(self.retry_cookie_headers[0])
                second = SimpleCookie(response.text)
                self.assertNotIn("retry", first)
                self.assertEqual("yes", first["request-only"].value)
                self.assertEqual("server", second["retry"].value)
                self.assertEqual("yes", second["request-only"].value)
                self.assertEqual({"retry": "server"}, {cookie.name: cookie.value for cookie in cookie_jar})

    async def test_reconnect_stream_resumes_after_a_partial_body(self) -> None:
        """A read failure must resume from the last byte yielded to the caller."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                self.disconnect_attempts = 0
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=2,
                    retry_backoff_factor=0,
                )
                await client.init_client()
                try:
                    async with client.reconnect_stream(HttpMethod.GET, f"{self.base_url}/disconnect-once") as stream:
                        body = b"".join([chunk async for chunk in stream.aiter_bytes(4)])
                finally:
                    await client.close_client()

                self.assertEqual(RANGE_BODY, body)
                self.assertEqual(1, self.disconnect_attempts)

    async def test_reconnect_reuses_user_cookie_and_exports_the_server_cookie(self) -> None:
        """A real reconnect keeps explicit input and can export the server cookie separately."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                self.reconnect_cookie_headers = []
                cookie_jar = CookieJar()
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=2,
                    retry_backoff_factor=0,
                    cookie_jar=cookie_jar,
                )
                await client.init_client()
                try:
                    async with client.reconnect_stream(
                        HttpMethod.GET,
                        f"{self.base_url}/cookie-disconnect-once",
                        cookies={"session": "request"},
                    ) as stream:
                        body = b"".join([chunk async for chunk in stream.aiter_bytes(4)])
                    client.export_cookies()
                finally:
                    await client.close_client()

                self.assertEqual(RANGE_BODY, body)
                self.assertEqual(2, len(self.reconnect_cookie_headers))
                self.assertEqual(
                    ["request", "request"],
                    [SimpleCookie(value)["session"].value for value in self.reconnect_cookie_headers],
                )
                self.assertEqual({"session": "server"}, {cookie.name: cookie.value for cookie in cookie_jar})

    async def test_resume_sends_no_if_range_and_accepts_another_etag(self) -> None:
        """Contract of 2026-10-18 (was: If-Range and reject a changed ETag): a resume checks the range, not validators."""

        client = MultiHttpClient(
            ClientType.AIOHTTP,
            max_connections=2,
            user_agent="Oldman-Test/1",
            retry_count=2,
            retry_backoff_factor=0,
        )
        await client.init_client()
        try:
            async with client.reconnect_stream(HttpMethod.GET, f"{self.base_url}/etag-disconnect") as stream:
                body = b"".join([chunk async for chunk in stream.aiter_bytes(2)])
        finally:
            await client.close_client()

        self.assertEqual(RANGE_BODY, body)
        self.assertEqual((None, None), self.etag_requests[0])
        self.assertEqual((f"bytes=6-{len(RANGE_BODY) - 1}", None), self.etag_requests[1])

    async def test_retryable_error_etag_is_not_reused_for_a_successful_body(self) -> None:
        """An error-page validator must never become If-Range for later content."""

        client = MultiHttpClient(
            ClientType.AIOHTTP,
            max_connections=2,
            user_agent="Oldman-Test/1",
            retry_count=3,
            retry_backoff_factor=0,
        )
        await client.init_client()
        try:
            async with client.reconnect_stream(
                HttpMethod.GET,
                f"{self.base_url}/stale-etag-disconnect",
            ) as stream:
                body = b"".join([chunk async for chunk in stream.aiter_bytes(16)])
        finally:
            await client.close_client()

        self.assertEqual(RANGE_BODY, body)
        self.assertEqual(
            [(None, None), (None, None), (f"bytes=5-{len(RANGE_BODY) - 1}", None)],
            self.stale_etag_requests,
        )

    async def test_clean_short_206_resumes_from_the_delivered_offset(self) -> None:
        """A clean EOF cannot complete a body shorter than its Content-Range."""

        client = MultiHttpClient(
            ClientType.AIOHTTP,
            max_connections=2,
            user_agent="Oldman-Test/1",
            retry_count=2,
            retry_backoff_factor=0,
        )
        await client.init_client()
        try:
            async with client.reconnect_stream(
                HttpMethod.GET,
                f"{self.base_url}/short-range",
                headers={"Range": "bytes=0-"},
            ) as stream:
                body = b"".join([chunk async for chunk in stream.aiter_bytes(4)])
        finally:
            await client.close_client()

        self.assertEqual(RANGE_BODY, body)
        self.assertEqual(["bytes=0-", f"bytes=10-{len(RANGE_BODY) - 1}"], self.short_ranges)

    async def test_unsolicited_206_adopts_its_actual_interval_before_resuming(self) -> None:
        """A valid initial 206 without a request Range resumes only that interval."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                self.unsolicited_ranges = []
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=2,
                    retry_backoff_factor=0,
                )
                await client.init_client()
                try:
                    async with client.reconnect_stream(
                        HttpMethod.GET,
                        f"{self.base_url}/unsolicited-partial",
                    ) as stream:
                        body = b"".join([chunk async for chunk in stream.aiter_bytes(16)])
                finally:
                    await client.close_client()

                self.assertEqual(RANGE_BODY[10:16], body)
                self.assertEqual([None, "bytes=13-15"], self.unsolicited_ranges)

    async def test_complete_unsolicited_206_without_content_range_is_accepted(self) -> None:
        """A nonconforming but complete initial 206 remains usable without resume."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=0,
                )
                await client.init_client()
                try:
                    async with client.reconnect_stream(
                        HttpMethod.GET,
                        f"{self.base_url}/unsolicited-partial-no-range",
                    ) as stream:
                        body = b"".join([chunk async for chunk in stream.aiter_bytes(16)])
                        self.assertFalse(stream.supports_range)
                finally:
                    await client.close_client()
                self.assertEqual(b"partial", body)

    async def test_206_body_cannot_exceed_its_declared_content_range(self) -> None:
        """A reconnecting stream must not yield bytes outside the validated range."""

        client = MultiHttpClient(
            ClientType.AIOHTTP,
            max_connections=2,
            user_agent="Oldman-Test/1",
            retry_count=0,
        )
        await client.init_client()
        try:
            with self.assertRaises(HttpRangeError):
                async with client.reconnect_stream(
                    HttpMethod.GET,
                    f"{self.base_url}/overlong-range",
                    headers={"Range": "bytes=0-9"},
                ) as stream:
                    _ = b"".join([chunk async for chunk in stream.aiter_bytes(4)])
        finally:
            await client.close_client()

    async def test_live_stream_reconnects_without_range_after_a_read_failure(self) -> None:
        """Every backend preserves pending live bytes and reconnects as a fresh GET."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                self.live_headers = []
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=2,
                    retry_backoff_factor=0,
                )
                await client.init_client()
                try:
                    async with client.reconnect_stream(
                        HttpMethod.GET,
                        f"{self.base_url}/live-disconnect",
                        live_stream=True,
                        headers={"Range": "bytes=100-", "If-Range": '"caller-value"'},
                    ) as stream:
                        # 大于断线前正文，覆盖代理使用大块读取时的 pending-byte 边界。
                        body = b"".join([chunk async for chunk in stream.aiter_bytes(2 * 1024 * 1024)])
                finally:
                    await client.close_client()

                self.assertEqual(b"firstsecond", body)
                self.assertEqual([(None, None), (None, None)], self.live_headers)

    async def test_live_reconnect_never_appends_error_pages_and_uses_one_budget(self) -> None:
        """Read failure and error responses share retries without yielding error bodies."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                self.live_error_attempts = 0
                body = bytearray()
                client = MultiHttpClient(
                    client_type,
                    retry_count=2,
                    retry_backoff_factor=0,
                )
                await client.init_client()
                try:
                    with self.assertRaises(HttpStatusError) as raised:
                        async with client.reconnect_stream(
                            HttpMethod.GET,
                            f"{self.base_url}/live-error-after-disconnect",
                            live_stream=True,
                        ) as stream:
                            async for chunk in stream.aiter_bytes(1024):
                                body.extend(chunk)
                finally:
                    await client.close_client()

                self.assertEqual(500, raised.exception.status_code)
                self.assertEqual(b"part", body)
                self.assertNotIn(b"error-page", body)
                self.assertEqual(3, self.live_error_attempts)

    async def test_all_backends_preserve_raw_and_decoded_content(self) -> None:
        """Buffered and streaming APIs expose raw and decoded gzip/deflate bytes."""

        compressed = gzip.compress(STREAM_BODY, mtime=0)
        deflated = zlib.compress(STREAM_BODY)
        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=0,
                    content_decoding=True,
                )
                await client.init_client()
                try:
                    response = await client.get(f"{self.base_url}/encoded")
                    self.assertEqual(STREAM_BODY, response.content)
                    self.assertEqual(compressed, response.raw_content())

                    async with client.stream(HttpMethod.GET, f"{self.base_url}/encoded") as stream:
                        self.assertEqual(compressed, await stream.raw_content())
                        self.assertEqual(STREAM_BODY, await stream.aread())

                    async with client.stream(HttpMethod.GET, f"{self.base_url}/encoded") as stream:
                        decoded = b"".join([chunk async for chunk in stream.aiter_bytes(3)])
                        self.assertEqual(STREAM_BODY, decoded)

                    async with client.stream(HttpMethod.GET, f"{self.base_url}/encoded") as stream:
                        raw = b"".join([chunk async for chunk in stream.aiter_raw(3)])
                        self.assertEqual(compressed, raw)

                    deflate_response = await client.get(f"{self.base_url}/deflate")
                    self.assertEqual(deflated, deflate_response.raw_content())
                    self.assertEqual(STREAM_BODY, deflate_response.content)

                    async with client.stream(HttpMethod.GET, f"{self.base_url}/deflate") as stream:
                        self.assertEqual(deflated, await stream.raw_content())
                        self.assertEqual(STREAM_BODY, await stream.aread())
                finally:
                    await client.close_client()

    async def test_all_backends_preserve_same_name_cookie_scope(self) -> None:
        """The canonical CookieJar must not collapse cookies by name."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                client = MultiHttpClient(
                    client_type,
                    max_connections=2,
                    user_agent="Oldman-Test/1",
                    retry_count=0,
                )
                await client.init_client()
                try:
                    response = await client.get(f"{self.base_url}/cookies")
                finally:
                    await client.close_client()

                self.assertEqual(
                    {
                        ("session", "/", "root", True, None, None, True),
                        ("session", "/nested", "nested", False, "Lax", "High", False),
                    },
                    {
                        (
                            cookie.name,
                            cookie.path,
                            cookie.value,
                            cookie.has_nonstandard_attr("HttpOnly"),
                            cookie.get_nonstandard_attr("SameSite"),
                            cookie.get_nonstandard_attr("Priority"),
                            cookie.has_nonstandard_attr("Partitioned"),
                        )
                        for cookie in response.cookies
                    },
                )

    async def test_aiohttp_native_jar_selects_the_most_specific_same_name_cookie(self) -> None:
        """The aiohttp transport keeps its native single-name selection behavior."""

        cookie_jar = CookieJar()
        cookie_jar.set_cookie(scoped_cookie("root", "/"))
        cookie_jar.set_cookie(scoped_cookie("nested", "/nested"))
        client = MultiHttpClient(
            ClientType.AIOHTTP,
            max_connections=2,
            user_agent="Oldman-Test/1",
            retry_count=0,
            cookie_jar=cookie_jar,
        )
        await client.init_client()
        try:
            root = await client.get(f"{self.base_url}/echo-cookie")
            nested = await client.get(f"{self.base_url}/nested/echo-cookie")
        finally:
            await client.close_client()

        self.assertEqual("session=root", root.text)
        self.assertEqual("session=nested", nested.text)

    async def test_bounded_range_keeps_its_end_when_resuming(self) -> None:
        """A reconnect must not turn an explicit bounded range into an open range."""

        client = MultiHttpClient(
            ClientType.AIOHTTP,
            max_connections=2,
            user_agent="Oldman-Test/1",
            retry_count=2,
            retry_backoff_factor=0,
        )
        await client.init_client()
        try:
            async with client.reconnect_stream(
                HttpMethod.GET,
                f"{self.base_url}/bounded-disconnect-once",
                headers={"Range": "bytes=5-12"},
            ) as stream:
                body = b"".join([chunk async for chunk in stream.aiter_bytes(2)])
        finally:
            await client.close_client()

        self.assertEqual(RANGE_BODY[5:13], body)
        # 断线时已经从 backend 读取的第三个字节必须先交付，再按下一个位置续传。
        self.assertEqual(["bytes=5-12", "bytes=8-12"], self.bounded_ranges)

    async def test_resume_continues_an_origin_that_resends_the_same_length(self) -> None:
        """Contract of 2026-10-18 (was: reject any 200 on resume): a full 200 of the same length skips the delivered part."""

        client = MultiHttpClient(
            ClientType.AIOHTTP,
            max_connections=2,
            user_agent="Oldman-Test/1",
            retry_count=2,
            retry_backoff_factor=0,
        )
        await client.init_client()
        try:
            async with client.reconnect_stream(HttpMethod.GET, f"{self.base_url}/ignore-resume") as stream:
                body = b"".join([chunk async for chunk in stream.aiter_bytes(2)])
        finally:
            await client.close_client()

        self.assertEqual(RANGE_BODY, body)
        self.assertEqual(1, self.ignore_resume_attempts)

    async def test_suffix_range_uses_the_first_content_range_for_resume(self) -> None:
        """A suffix range must become an absolute range only after the first 206."""

        client = MultiHttpClient(
            ClientType.AIOHTTP,
            max_connections=2,
            user_agent="Oldman-Test/1",
            retry_count=2,
            retry_backoff_factor=0,
        )
        await client.init_client()
        try:
            async with client.reconnect_stream(
                HttpMethod.GET,
                f"{self.base_url}/suffix-disconnect-once",
                headers={"Range": "bytes=-8"},
            ) as stream:
                body = b"".join([chunk async for chunk in stream.aiter_bytes(2)])
        finally:
            await client.close_client()

        self.assertEqual(RANGE_BODY[-8:], body)
        self.assertEqual(["bytes=-8", f"bytes=21-{len(RANGE_BODY) - 1}"], self.suffix_ranges)

    async def test_suffix_range_rejects_a_different_interval(self) -> None:
        """A suffix response must contain exactly the last requested N bytes."""

        client = MultiHttpClient(
            ClientType.AIOHTTP,
            max_connections=2,
            user_agent="Oldman-Test/1",
            retry_count=0,
        )
        await client.init_client()
        try:
            with self.assertRaises(HttpRangeError):
                async with client.reconnect_stream(
                    HttpMethod.GET,
                    f"{self.base_url}/wrong-suffix",
                    headers={"Range": "bytes=-8"},
                ):
                    pass
        finally:
            await client.close_client()

    async def test_resume_rejects_a_mismatched_content_range(self) -> None:
        """A wrong 206 start offset must not be appended to delivered bytes."""

        client = MultiHttpClient(
            ClientType.AIOHTTP,
            max_connections=2,
            user_agent="Oldman-Test/1",
            retry_count=2,
            retry_backoff_factor=0,
        )
        await client.init_client()
        try:
            with self.assertRaises(HttpRangeError):
                async with client.reconnect_stream(HttpMethod.GET, f"{self.base_url}/mismatch-resume") as stream:
                    _ = b"".join([chunk async for chunk in stream.aiter_bytes(2)])
        finally:
            await client.close_client()

    async def test_resume_rejects_a_changed_resource_length(self) -> None:
        """A changed total length must not be appended to an earlier partial body."""

        client = MultiHttpClient(
            ClientType.AIOHTTP,
            max_connections=2,
            user_agent="Oldman-Test/1",
            retry_count=2,
            retry_backoff_factor=0,
        )
        await client.init_client()
        try:
            with self.assertRaises(HttpRangeError):
                async with client.reconnect_stream(HttpMethod.GET, f"{self.base_url}/changed-total-resume") as stream:
                    _ = b"".join([chunk async for chunk in stream.aiter_bytes(2)])
        finally:
            await client.close_client()

    async def test_tls_verification_is_secure_by_default_and_constructor_scoped(self) -> None:
        """All backends reject a self-signed server unless explicitly opted out."""

        tls_requests = 0

        async def tls_response(request: web.Request) -> web.Response:
            """Count application requests that completed the TLS handshake."""

            nonlocal tls_requests
            del request
            tls_requests += 1
            return web.Response(status=200, text="secure")

        with tempfile.TemporaryDirectory() as directory:
            app = web.Application()
            app.router.add_get("/secure", tls_response)
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(
                runner,
                "127.0.0.1",
                0,
                ssl_context=self_signed_server_context(Path(directory)),
            )
            await site.start()
            assert site._server is not None
            server = cast(asyncio.Server, site._server)
            port = server.sockets[0].getsockname()[1]
            url = f"https://127.0.0.1:{port}/secure"
            loop = asyncio.get_running_loop()
            previous_exception_handler = loop.get_exception_handler()
            loop.set_exception_handler(lambda _loop, _context: None)
            try:
                for client_type in ClientType:
                    with self.subTest(client_type=client_type, verify=True):
                        client = MultiHttpClient(client_type, retry_count=0)
                        await client.init_client()
                        try:
                            with self.assertRaises(TLS_VERIFY_ERRORS):
                                await client.get(url)
                            if client_type == ClientType.CURL_CFFI:
                                # curl_cffi 的极短 TLS 失败曾在复用 session 时
                                # 产生空 URL 响应；连续两次必须仍抛原始传输错误。
                                for _attempt in range(2):
                                    with self.assertRaises(TLS_VERIFY_ERRORS):
                                        async with client.stream(HttpMethod.GET, url):
                                            pass
                        finally:
                            await client.close_client()

                    with self.subTest(client_type=client_type, verify=False):
                        client = MultiHttpClient(client_type, retry_count=0, verify=False)
                        await client.init_client()
                        try:
                            response = await client.get(url)
                            self.assertEqual("secure", response.text)
                            with self.assertRaisesRegex(TypeError, "构造 MultiHttpClient"):
                                await client.get(url, verify=False)
                            with self.assertRaisesRegex(TypeError, "构造 MultiHttpClient"):
                                async with client.stream(HttpMethod.GET, url, verify=False):
                                    pass
                            with self.assertRaisesRegex(TypeError, "构造 MultiHttpClient"):
                                async with client.reconnect_stream(HttpMethod.GET, url, verify=False):
                                    pass
                        finally:
                            await client.close_client()

                # Stream 和 reconnect 共用 MultiHttpClient 的 TLS/重试路径，
                # 另用全新 backend 验证它们不会执行历史上的 HTTPS 降级。
                for entrypoint in ("stream", "reconnect_stream"):
                    with self.subTest(entrypoint=entrypoint):
                        client = MultiHttpClient(ClientType.HTTPX, retry_count=0)
                        await client.init_client()
                        try:
                            with self.assertRaises(TLS_VERIFY_ERRORS):
                                if entrypoint == "stream":
                                    async with client.stream(HttpMethod.GET, url):
                                        pass
                                else:
                                    async with client.reconnect_stream(HttpMethod.GET, url):
                                        pass
                        finally:
                            await client.close_client()
            finally:
                await runner.cleanup()
                # TLS handshake failures may schedule their server-side callback
                # one event-loop turn after the client has already received its error.
                await asyncio.sleep(0)
                loop.set_exception_handler(previous_exception_handler)

        self.assertEqual(len(ClientType), tls_requests)

    async def test_curl_stream_close_interrupts_download_and_keeps_session_usable(self) -> None:
        """Closing curl after one chunk must be prompt and leave its pool reusable."""

        client = MultiHttpClient(
            ClientType.CURL_CFFI,
            max_connections=1,
            user_agent="Oldman-Test/1",
            retry_count=0,
        )
        await client.init_client()
        try:
            started = time.perf_counter()
            async with client.stream(HttpMethod.GET, f"{self.base_url}/slow-stream") as stream:
                iterator = stream.aiter_raw()
                self.assertEqual(b"first", await anext(iterator))
                await asyncio.wait_for(stream.aclose(), timeout=0.5)
            elapsed = time.perf_counter() - started
            self.slow_stream_release.set()

            response = await asyncio.wait_for(client.get(f"{self.base_url}/json"), timeout=1.0)
            self.assertEqual(201, response.status_code)
            self.assertLess(elapsed, 0.5)
        finally:
            self.slow_stream_release.set()
            await client.close_client()

    async def test_curl_browser_fingerprint_keeps_its_own_accept_encoding(self) -> None:
        """A curl browser fingerprint sends the browser's Accept-Encoding; every other request keeps Oldman's.

        Without a fingerprint Oldman writes gzip, deflate (decoding on) or identity (decoding off). A
        fingerprint whose Accept-Encoding were replaced would no longer look like that browser.
        """

        fingerprint = "gzip, deflate, br, zstd"
        cases = [
            (client_type, user_agent, decoding)
            for client_type in ClientType
            for user_agent in ("Oldman-Test/1", "chrome")
            for decoding in (False, True)
            if user_agent == "Oldman-Test/1" or client_type == ClientType.CURL_CFFI
        ]
        for client_type, user_agent, decoding in cases:
            with self.subTest(client_type=client_type, user_agent=user_agent, decoding=decoding):
                client = MultiHttpClient(client_type, content_decoding=decoding, retry_count=0)
                await client.init_client()
                try:
                    response = await client.get(f"{self.base_url}/accept-encoding", headers={"User-Agent": user_agent})
                finally:
                    await client.close_client()
                if user_agent == "chrome":
                    sent = brotli.decompress(response.raw_content())
                    self.assertEqual(fingerprint.encode(), sent)
                    # Decoding on: the br body comes back decoded. Off: the caller gets the wire bytes.
                    self.assertEqual(sent if decoding else response.raw_content(), response.content)
                else:
                    self.assertEqual("gzip, deflate" if decoding else "identity", response.text)

    async def test_a_user_agent_with_a_slash_or_a_space_is_never_taken_for_a_browser_fingerprint(self) -> None:
        """No fingerprint name has a "/" or whitespace: such a value is sent as it is; the rest is decided as before.

        Values like "curl/8.0" or "chrome (custom build)" used to be taken for fingerprint names, and every request
        with them failed with ImpersonateError. A value that has neither, starts like a fingerprint and is not one
        (a typo, or a version curl_cffi dropped) still fails loudly instead of going out as a User-Agent, and a value
        that does not start like one ("tor") is still sent as it is.
        """

        client = MultiHttpClient(ClientType.CURL_CFFI, retry_count=0, user_agent="Oldman-Test/1")
        await client.init_client()
        try:
            for user_agent in ("chrome (custom build)", "curl/8.0", "Chrome/120.0.0.0 Safari/537.36", "safari-like/1"):
                with self.subTest(user_agent=user_agent):
                    response = await client.get(f"{self.base_url}/client-headers", headers={"User-Agent": user_agent})
                    self.assertEqual(f"{user_agent}\nidentity", response.text)
            with self.subTest(user_agent="curl"):
                response = await client.get(f"{self.base_url}/client-headers", headers={"User-Agent": "curl"})
                self.assertEqual("Oldman-Test/1\nidentity", response.text)
            for name in ("chrome", "chrome124", "edge"):
                with self.subTest(user_agent=name):
                    response = await client.get(f"{self.base_url}/client-headers", headers={"User-Agent": name})
                    sent_user_agent, sent_encoding = response.text.split("\n")
                    self.assertTrue(sent_user_agent.startswith("Mozilla/5.0"), sent_user_agent)
                    self.assertIn("br", sent_encoding)
            with self.subTest(user_agent="tor"):
                response = await client.get(f"{self.base_url}/client-headers", headers={"User-Agent": "tor"})
                self.assertEqual("tor\nidentity", response.text)
            with self.subTest(user_agent="chrome_124"), self.assertRaises(ImpersonateError):
                await client.get(f"{self.base_url}/client-headers", headers={"User-Agent": "chrome_124"})
        finally:
            await client.close_client()

    async def test_a_callers_accept_encoding_wins_over_a_browser_fingerprint(self) -> None:
        """SimpleStreamProxy writes Accept-Encoding: identity to parse playlists; a fingerprint must not replace it."""

        for decoding in (False, True):
            with self.subTest(decoding=decoding):
                client = MultiHttpClient(ClientType.CURL_CFFI, content_decoding=decoding, retry_count=0)
                await client.init_client()
                try:
                    response = await client.get(f"{self.base_url}/accept-encoding", headers={"User-Agent": "chrome", "Accept-Encoding": "identity"})
                finally:
                    await client.close_client()
                self.assertEqual("identity", response.text)

    async def test_curl_stream_failing_before_headers_returns_its_handle_once(self) -> None:
        """A curl stream that fails before its headers leaves its handle in the pool once.

        curl_cffi 0.15.0 returned it when raising and again when its download task ended. With other
        streams open the pool had room for the second copy, so the next two requests shared one
        handle and both failed.
        """

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            unused_port = probe.getsockname()[1]
        client = MultiHttpClient(ClientType.CURL_CFFI, max_connections=4, user_agent="Oldman-Test/1", retry_count=0)
        await client.init_client()
        try:
            async with (
                client.stream(HttpMethod.GET, f"{self.base_url}/slow-stream"),
                client.stream(HttpMethod.GET, f"{self.base_url}/slow-stream"),
            ):
                with self.assertRaises(CurlError):
                    async with client.stream(HttpMethod.GET, f"http://127.0.0.1:{unused_port}/"):
                        pass
                responses = await asyncio.wait_for(
                    asyncio.gather(*(client.get(f"{self.base_url}/json") for _ in range(2))),
                    timeout=2,
                )
            self.assertEqual([201, 201], [response.status_code for response in responses])
        finally:
            self.slow_stream_release.set()
            await client.close_client()


RECOVERY_BODY = bytes(range(256)) * 400


async def _read_reconnect(
    origin: RawOrigin,
    client_type: ClientType,
    *,
    headers: dict[str, str] | None = None,
    live_stream: bool = False,
    chunk_size: int = 8192,
    content_decoding: bool = False,
    no_retry_statuses: list[int] | None = None,
    stop_after: int | None = None,
) -> tuple[int | None, HttpHeaders, bytes]:
    """Read one reconnect stream from the origin; return its public status, headers and output."""

    client = MultiHttpClient(
        client_type,
        retry_count=3,
        retry_backoff_factor=0,
        connect_timeout=3,
        read_timeout=3,
        content_decoding=content_decoding,
        no_retry_statuses=no_retry_statuses,
    )
    await client.init_client()
    body = bytearray()
    try:
        async with (
            origin.serve() as base_url,
            client.reconnect_stream(HttpMethod.GET, f"{base_url}/file", headers=headers or {}, live_stream=live_stream) as stream,
        ):
            async for piece in stream.aiter_bytes(chunk_size):
                body.extend(piece)
                if stop_after is not None and len(body) >= stop_after:
                    break
            return stream.status_code, stream.response_headers, bytes(body)
    finally:
        await client.close_client()


def _cut_then_ranges(first: bytes, cut: int, extra: dict[str, str | int] | None = None) -> RawOrigin:
    """200 with a Content-Length cut at `cut`; Range requests get the matching 206."""

    def answer(attempt: int, headers: dict[str, str]) -> bytes:
        interval = requested_range(headers, len(first))
        if interval is None:
            return response_head("200 OK", {"Content-Length": len(first), "X-Hop": attempt, **(extra or {})}) + first[:cut]
        start, end = interval
        return (
            response_head(
                "206 Partial Content",
                {"Content-Range": f"bytes {start}-{end}/{len(first)}", "Content-Length": end - start + 1, "X-Hop": attempt, **(extra or {})},
            )
            + first[start : end + 1]
        )

    return RawOrigin(answer)


class ReconnectStreamRecoveryTest(unittest.IsolatedAsyncioTestCase):
    """What a reconnect stream hands over when the origin cuts, refuses or resends (2026-10-18 contract)."""

    async def test_a_range_refused_with_416_is_asked_again_without_it(self) -> None:
        """ffmpeg sends bytes=0-; an origin that refuses any Range still serves the whole body, once, unless 416 is no-retry."""

        def answer(attempt: int, headers: dict[str, str]) -> bytes:
            if "range" in headers:
                return response_head("416 Range Not Satisfiable", {"Content-Range": f"bytes */{len(RECOVERY_BODY)}", "Content-Length": 0})
            return response_head("200 OK", {"Content-Length": len(RECOVERY_BODY)}) + RECOVERY_BODY

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                origin = RawOrigin(answer)
                status, headers, body = await _read_reconnect(origin, client_type, headers={"Range": "bytes=0-"})
                self.assertEqual((200, RECOVERY_BODY), (status, body))
                self.assertNotIn("content-range", headers)
                self.assertEqual(["bytes=0-", None], [request.get("range") for request in origin.requests])

                origin = RawOrigin(answer)
                status, _, body = await _read_reconnect(origin, client_type, headers={"Range": "bytes=0-"}, no_retry_statuses=[404, 416])
                self.assertEqual((416, b""), (status, body))
                self.assertEqual(1, len(origin.requests))

    async def test_the_body_is_handed_over_as_it_arrives(self) -> None:
        """A slow origin's first bytes arrive at once, not after a 2MB chunk has filled."""

        async def trickle() -> AsyncIterator[bytes]:
            yield response_head("200 OK", {"Content-Type": "video/mp2t", "Transfer-Encoding": "chunked"})
            for _ in range(10):
                yield chunk_frame(RECOVERY_BODY[:16384])
                await asyncio.sleep(0.1)
            yield b"0\r\n\r\n"

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                client = MultiHttpClient(client_type, retry_count=0, connect_timeout=3, read_timeout=3)
                await client.init_client()
                origin = RawOrigin(lambda attempt, headers: trickle())
                try:
                    async with origin.serve() as base_url, client.reconnect_stream(HttpMethod.GET, f"{base_url}/file") as stream:
                        started = time.perf_counter()
                        pieces = stream.aiter_bytes(2 * 1024 * 1024)
                        first = await anext(pieces)
                        first_after = time.perf_counter() - started
                        rest = b"".join([piece async for piece in pieces])
                finally:
                    await client.close_client()
                self.assertLess(first_after, 0.5)
                self.assertEqual(RECOVERY_BODY[:16384] * 10, first + rest)

    async def test_an_internal_resume_keeps_the_first_status_and_headers(self) -> None:
        """The caller saw 200 and its headers; a resumed 206 underneath does not replace them."""

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                origin = _cut_then_ranges(RECOVERY_BODY, 30000)
                status, headers, body = await _read_reconnect(origin, client_type)
                self.assertEqual((200, "1", RECOVERY_BODY), (status, headers.get("x-hop"), body))
                self.assertEqual(f"bytes=30000-{len(RECOVERY_BODY) - 1}", origin.requests[1].get("range"))

    async def test_a_resume_onto_a_node_with_another_etag_is_accepted(self) -> None:
        """CDN nodes serve the same bytes under different ETags; resume sends no If-Range and checks the range only."""

        def answer(attempt: int, headers: dict[str, str]) -> bytes:
            etag = f'"node-{attempt}"'
            interval = requested_range(headers, len(RECOVERY_BODY))
            # A node that honours If-Range would resend everything for a validator it does not know.
            if interval is None or headers.get("if-range") not in (None, etag):
                body = RECOVERY_BODY[:30000] if attempt == 1 else RECOVERY_BODY
                return response_head("200 OK", {"ETag": etag, "Accept-Ranges": "bytes", "Content-Length": len(RECOVERY_BODY)}) + body
            start, end = interval
            return (
                response_head(
                    "206 Partial Content",
                    {"ETag": etag, "Content-Range": f"bytes {start}-{end}/{len(RECOVERY_BODY)}", "Content-Length": end - start + 1},
                )
                + RECOVERY_BODY[start : end + 1]
            )

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                origin = RawOrigin(answer)
                _, _, body = await _read_reconnect(origin, client_type)
                self.assertEqual(RECOVERY_BODY, body)
                self.assertEqual(
                    (f"bytes=30000-{len(RECOVERY_BODY) - 1}", None), (origin.requests[1].get("range"), origin.requests[1].get("if-range"))
                )

    async def test_an_origin_that_resends_everything_is_continued_when_it_can_be_matched(self) -> None:
        """A full 200 on resume skips what was delivered when its length (or, without one, its strong ETag) matches."""

        def sized(resend_length: int):
            def answer(attempt: int, headers: dict[str, str]) -> bytes:
                if attempt == 1:
                    return response_head("200 OK", {"Content-Length": len(RECOVERY_BODY)}) + RECOVERY_BODY[:30000]
                resent = (RECOVERY_BODY * 2)[:resend_length]
                return response_head("200 OK", {"Content-Length": len(resent)}) + resent

            return answer

        def lengthless(first_etag: str | None, resend_etag: str | None):
            def answer(attempt: int, headers: dict[str, str]) -> bytes:
                etag = first_etag if attempt == 1 else resend_etag
                head = response_head("200 OK", {"Transfer-Encoding": "chunked", **({"ETag": etag} if etag else {})})
                if attempt == 1:
                    return head + chunk_frame(RECOVERY_BODY[:30000])
                return head + chunk_frame(RECOVERY_BODY) + b"0\r\n\r\n"

            return answer

        cases = [
            ("same length", sized(len(RECOVERY_BODY)), True),
            ("other length", sized(len(RECOVERY_BODY) + 10), False),
            ("no length, same strong ETag", lengthless('"v1"', '"v1"'), True),
            ("no length, no ETag", lengthless(None, None), False),
        ]
        for client_type in ClientType:
            for name, answer, continued in cases:
                with self.subTest(client_type=client_type, case=name):
                    origin = RawOrigin(answer)
                    if continued:
                        _, _, body = await _read_reconnect(origin, client_type)
                        self.assertEqual(RECOVERY_BODY, body)
                    else:
                        delivered = bytearray()
                        client = MultiHttpClient(client_type, retry_count=3, retry_backoff_factor=0, connect_timeout=3, read_timeout=3)
                        await client.init_client()
                        try:
                            with self.assertRaises(HttpRangeError):
                                async with origin.serve() as base_url, client.reconnect_stream(HttpMethod.GET, f"{base_url}/file") as stream:
                                    async for piece in stream.aiter_bytes(8192):
                                        delivered.extend(piece)
                        finally:
                            await client.close_client()
                        # Only what the first response delivered: nothing of the resent, different content.
                        self.assertEqual(RECOVERY_BODY[:30000], bytes(delivered))
                    self.assertEqual(2, len(origin.requests))

    async def test_a_multipart_response_is_replayed_and_its_delivered_part_compared(self) -> None:
        """A multipart 206 is rebuilt by the server each time: resume replays the request and compares the delivered bytes."""

        def multipart(second_part: bytes) -> bytes:
            return (
                b"--XYZ\r\nContent-Type: text/plain\r\nContent-Range: bytes 0-9/100\r\n\r\n"
                + RECOVERY_BODY[:10]
                + b"\r\n--XYZ\r\nContent-Type: text/plain\r\nContent-Range: bytes 20-29/100\r\n\r\n"
                + second_part
                + b"\r\n--XYZ--\r\n"
            )

        original = multipart(RECOVERY_BODY[20:30])

        def replayed(replay: bytes):
            def answer(attempt: int, headers: dict[str, str]) -> bytes:
                body = original[:40] if attempt == 1 else replay
                return (
                    response_head("206 Partial Content", {"Content-Type": "multipart/byteranges; boundary=XYZ", "Content-Length": len(original)})
                    + body
                )

            return answer

        changed = original[:20] + b"#" + original[21:]
        for client_type in ClientType:
            with self.subTest(client_type=client_type, replay="same"):
                origin = RawOrigin(replayed(original))
                status, _, body = await _read_reconnect(origin, client_type, headers={"Range": "bytes=0-9,20-29"}, chunk_size=16)
                self.assertEqual((206, original), (status, body))
                self.assertEqual(["bytes=0-9,20-29", "bytes=0-9,20-29"], [request.get("range") for request in origin.requests])
            with self.subTest(client_type=client_type, replay="changed"):
                with self.assertRaises(HttpRangeError):
                    await _read_reconnect(RawOrigin(replayed(changed)), client_type, headers={"Range": "bytes=0-9,20-29"}, chunk_size=16)

    async def test_a_declared_live_stream_that_ends_at_close_is_reconnected(self) -> None:
        """A live body without length or chunking ends by closing; for a live stream that is an interruption."""

        def close_delimited(attempt: int, headers: dict[str, str]) -> bytes:
            return response_head("200 OK", {"Content-Type": "video/mp2t", "Connection": "close"}) + bytes([attempt]) * 10000

        def chunked_end(attempt: int, headers: dict[str, str]) -> bytes:
            return (
                response_head("200 OK", {"Content-Type": "video/mp2t", "Transfer-Encoding": "chunked"})
                + chunk_frame(bytes([attempt]) * 10000)
                + b"0\r\n\r\n"
            )

        for client_type in ClientType:
            with self.subTest(client_type=client_type, end="close"):
                origin = RawOrigin(close_delimited)
                _, _, body = await _read_reconnect(origin, client_type, live_stream=True, stop_after=25000)
                self.assertEqual(bytes([1]) * 10000 + bytes([2]) * 10000, body[:20000])
                self.assertEqual(3, len(origin.requests))
            with self.subTest(client_type=client_type, end="chunked terminator"):
                origin = RawOrigin(chunked_end)
                _, _, body = await _read_reconnect(origin, client_type, live_stream=True)
                self.assertEqual(bytes([1]) * 10000, body)
                self.assertEqual(1, len(origin.requests))

    async def test_a_client_that_decodes_gets_decoded_output_across_a_resume(self) -> None:
        """content_decoding=True: the wrapper decodes, resumes by compressed offsets and drops the encoding headers."""

        compressed = gzip.compress(RECOVERY_BODY, mtime=0)
        for client_type in ClientType:
            for decoding in (True, False):
                with self.subTest(client_type=client_type, decoding=decoding):
                    origin = _cut_then_ranges(compressed, len(compressed) // 2, {"Content-Encoding": "gzip"})
                    _, headers, body = await _read_reconnect(origin, client_type, content_decoding=decoding)
                    self.assertEqual(f"bytes={len(compressed) // 2}-{len(compressed) - 1}", origin.requests[1].get("range"))
                    if decoding:
                        self.assertEqual(RECOVERY_BODY, body)
                        self.assertNotIn("content-encoding", headers)
                        self.assertNotIn("content-length", headers)
                    else:
                        self.assertEqual(compressed, body)
                        self.assertEqual("gzip", headers.get("content-encoding"))

    async def test_a_206_that_gives_only_part_of_the_requested_range_is_accepted(self) -> None:
        """A server may answer less than was asked (a CDN gives the first 1 MB for bytes=0-): that 206 is the response.

        It must still start where the caller asked and stay inside the request; an interruption resumes within it.
        """

        def capped(first: int, last: int, cut: int | None = None):
            def answer(attempt: int, headers: dict[str, str]) -> bytes:
                interval = requested_range(headers, len(RECOVERY_BODY))
                assert interval is not None
                start = interval[0] if attempt > 1 else first
                body = RECOVERY_BODY[start : last + 1]
                if attempt == 1 and cut is not None:
                    body = body[:cut]
                head = response_head(
                    "206 Partial Content",
                    {"Content-Range": f"bytes {start}-{last}/{len(RECOVERY_BODY)}", "Content-Length": last - start + 1},
                )
                return head + body

            return answer

        for client_type in ClientType:
            for requested, first, last, cut in (("bytes=0-", 0, 1023, None), ("bytes=100-4999", 100, 1099, None), ("bytes=0-", 0, 1023, 500)):
                with self.subTest(client_type=client_type, requested=requested, cut=cut):
                    origin = RawOrigin(capped(first, last, cut))
                    status, headers, body = await _read_reconnect(origin, client_type, headers={"Range": requested})
                    self.assertEqual((206, RECOVERY_BODY[first : last + 1]), (status, body))
                    self.assertEqual(f"bytes {first}-{last}/{len(RECOVERY_BODY)}", headers.get("content-range"))
                    if cut is not None:
                        self.assertEqual(f"bytes={first + cut}-{last}", origin.requests[1].get("range"))
            for requested, answer in (
                ("bytes=0-", capped(10, 1023)),
                ("bytes=0-99", capped(0, 199)),
            ):
                with self.subTest(client_type=client_type, requested=requested, rejected=True):
                    with self.assertRaises(HttpRangeError):
                        await _read_reconnect(RawOrigin(answer), client_type, headers={"Range": requested})

    async def test_a_lengthless_body_whose_resume_is_answered_416_at_its_end_is_complete(self) -> None:
        """All bytes arrived but not the end of the chunked body: resuming at the total length gets 416 bytes */N."""

        def answer(attempt: int, headers: dict[str, str]) -> bytes:
            if attempt == 1:
                return response_head("200 OK", {"Transfer-Encoding": "chunked"}) + chunk_frame(RECOVERY_BODY)
            return response_head("416 Range Not Satisfiable", {"Content-Range": f"bytes */{len(RECOVERY_BODY)}", "Content-Length": 0})

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                origin = RawOrigin(answer)
                _, _, body = await _read_reconnect(origin, client_type)
                self.assertEqual(RECOVERY_BODY, body)
                self.assertEqual(f"bytes={len(RECOVERY_BODY)}-", origin.requests[1].get("range"))

    async def test_a_compressed_body_completed_by_a_416_is_still_checked_for_truncation(self) -> None:
        """All entity bytes arrived, but they are half a gzip stream: decoding must still report the truncation."""

        compressed = gzip.compress(RECOVERY_BODY * 4, mtime=0)
        half = compressed[: len(compressed) // 2]

        def answer(attempt: int, headers: dict[str, str]) -> bytes:
            if attempt == 1:
                return response_head("200 OK", {"Transfer-Encoding": "chunked", "Content-Encoding": "gzip"}) + chunk_frame(half)
            return response_head("416 Range Not Satisfiable", {"Content-Range": f"bytes */{len(half)}", "Content-Length": 0})

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                origin = RawOrigin(answer)
                with self.assertRaises(HttpContentDecodingError):
                    await _read_reconnect(origin, client_type, content_decoding=True)
                self.assertEqual(f"bytes={len(half)}-", origin.requests[1].get("range"))

    async def test_a_reconnect_stream_without_a_body_but_with_a_content_encoding_is_empty(self) -> None:
        """A 304 or a Content-Length: 0 response that names gzip has nothing to decode."""

        def bodiless(status: str, extra: dict[str, str | int]):
            def answer(attempt: int, headers: dict[str, str]) -> bytes:
                return response_head(status, {"Content-Encoding": "gzip", **extra})

            return answer

        cases: list[tuple[str, dict[str, str | int]]] = [("304 Not Modified", {}), ("200 OK", {"Content-Length": 0})]
        for status, extra in cases:
            for client_type in ClientType:
                with self.subTest(status=status, client_type=client_type):
                    _, _, body = await _read_reconnect(
                        RawOrigin(bodiless(status, extra)), client_type, content_decoding=True, no_retry_statuses=[304]
                    )
                    self.assertEqual(b"", body)

    async def test_a_body_the_wrapper_finds_short_ends_in_http_range_error_with_its_url(self) -> None:
        """When the wrapper itself sees too few bytes and the retries run out, it raises HttpRangeError naming the URL."""

        def short_resumes(attempt: int, headers: dict[str, str]) -> bytes:
            # Every answer ends cleanly; the resumes bring no new byte.
            if attempt == 1:
                return response_head("206 Partial Content", {"Content-Range": "bytes 0-99/100", "Content-Length": 50}) + RECOVERY_BODY[:50]
            return response_head("206 Partial Content", {"Content-Range": "bytes 50-99/100", "Content-Length": 0})

        def short_resend(attempt: int, headers: dict[str, str]) -> bytes:
            # Lengthless and strongly validated; the full resend stops before what was already delivered.
            head = response_head("200 OK", {"Transfer-Encoding": "chunked", "ETag": '"v1"'})
            if attempt == 1:
                return head + chunk_frame(RECOVERY_BODY[:30000])
            return head + chunk_frame(RECOVERY_BODY[:20000]) + b"0\r\n\r\n"

        for name, answer, headers, delivered in (
            ("206 stuck short", short_resumes, {"Range": "bytes=0-"}, 50),
            ("resend shorter than delivered", short_resend, {}, 30000),
        ):
            for client_type in ClientType:
                with self.subTest(case=name, client_type=client_type):
                    origin = RawOrigin(answer)
                    body = bytearray()
                    client = MultiHttpClient(client_type, retry_count=2, retry_backoff_factor=0, connect_timeout=3, read_timeout=3)
                    await client.init_client()
                    try:
                        with self.assertRaises(HttpRangeError) as raised:
                            async with (
                                origin.serve() as base_url,
                                client.reconnect_stream(HttpMethod.GET, f"{base_url}/file", headers=headers) as stream,
                            ):
                                async for piece in stream.aiter_bytes(8192):
                                    body.extend(piece)
                    finally:
                        await client.close_client()
                    self.assertIn("/file", str(raised.exception))
                    # The wrapper's own finding stays reachable for whoever logs or inspects the error.
                    self.assertIsInstance(raised.exception.__cause__, asyncio.IncompleteReadError)
                    self.assertEqual(delivered, len(body))

    async def test_new_bytes_restore_the_retry_budget(self) -> None:
        """Agreed rule: each resume that brings new bytes restores the budget, so a flaky origin still finishes."""

        def ten_thousand_at_a_time(attempt: int, headers: dict[str, str]) -> bytes:
            interval = requested_range(headers, len(RECOVERY_BODY)) or (0, len(RECOVERY_BODY) - 1)
            start, end = interval
            head = response_head(
                "206 Partial Content" if "range" in headers else "200 OK",
                {"Content-Length": end - start + 1, **({"Content-Range": f"bytes {start}-{end}/{len(RECOVERY_BODY)}"} if "range" in headers else {})},
            )
            return head + RECOVERY_BODY[start : min(start + 10000, end + 1)]

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                origin = RawOrigin(ten_thousand_at_a_time)
                client = MultiHttpClient(client_type, retry_count=1, retry_backoff_factor=0, connect_timeout=3, read_timeout=3)
                await client.init_client()
                try:
                    async with origin.serve() as base_url, client.reconnect_stream(HttpMethod.GET, f"{base_url}/file") as stream:
                        body = b"".join([piece async for piece in stream.aiter_bytes(8192)])
                finally:
                    await client.close_client()
                self.assertEqual(RECOVERY_BODY, body)
                self.assertEqual(11, len(origin.requests))

    async def test_asking_again_without_a_refused_range_uses_no_retry(self) -> None:
        """Agreed rule (W2): re-asking without the refused Range is not a retry, so even retry_count=0 gets the body."""

        def refuses_range(attempt: int, headers: dict[str, str]) -> bytes:
            if "range" in headers:
                return response_head("416 Range Not Satisfiable", {"Content-Range": f"bytes */{len(RECOVERY_BODY)}", "Content-Length": 0})
            return response_head("200 OK", {"Content-Length": len(RECOVERY_BODY)}) + RECOVERY_BODY

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                origin = RawOrigin(refuses_range)
                client = MultiHttpClient(client_type, retry_count=0, connect_timeout=3, read_timeout=3)
                await client.init_client()
                try:
                    async with (
                        origin.serve() as base_url,
                        client.reconnect_stream(HttpMethod.GET, f"{base_url}/file", headers={"Range": "bytes=0-"}) as stream,
                    ):
                        body = b"".join([piece async for piece in stream.aiter_bytes(8192)])
                        status = stream.status_code
                finally:
                    await client.close_client()
                self.assertEqual((200, RECOVERY_BODY), (status, body))
                self.assertEqual(2, len(origin.requests))

    async def test_a_206_resumed_by_a_full_200_still_ends_at_its_own_range(self) -> None:
        """The caller asked for bytes 10-19; a full 200 on resume is skipped to the delivered offset and cut at 19."""

        def answer(attempt: int, headers: dict[str, str]) -> bytes:
            if attempt == 1:
                return (
                    response_head("206 Partial Content", {"Content-Range": f"bytes 10-19/{len(RECOVERY_BODY)}", "Content-Length": 10})
                    + RECOVERY_BODY[10:14]
                )
            return response_head("200 OK", {"Content-Length": len(RECOVERY_BODY)}) + RECOVERY_BODY

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                status, _, body = await _read_reconnect(RawOrigin(answer), client_type, headers={"Range": "bytes=10-19"})
                self.assertEqual((206, RECOVERY_BODY[10:20]), (status, body))

    async def test_decoding_rules_of_the_wrapper(self) -> None:
        """A truncated gzip with a clean end, a corrupt body, a resume with another encoding, a 206 and a HEAD."""

        compressed = gzip.compress(RECOVERY_BODY, mtime=0)

        def truncated(attempt: int, headers: dict[str, str]) -> bytes:
            data = compressed[: len(compressed) // 2]
            return response_head("200 OK", {"Transfer-Encoding": "chunked", "Content-Encoding": "gzip"}) + chunk_frame(data) + b"0\r\n\r\n"

        def corrupt(attempt: int, headers: dict[str, str]) -> bytes:
            return response_head("200 OK", {"Content-Length": 20, "Content-Encoding": "gzip"}) + b"not a gzip stream!!!"

        def other_encoding_on_resume(attempt: int, headers: dict[str, str]) -> bytes:
            if attempt == 1:
                return response_head("200 OK", {"Content-Length": len(compressed), "Content-Encoding": "gzip"}) + compressed[:100]
            start = int(headers["range"].removeprefix("bytes=").split("-")[0])
            return (
                response_head(
                    "206 Partial Content",
                    {"Content-Range": f"bytes {start}-{len(compressed) - 1}/{len(compressed)}", "Content-Length": len(compressed) - start},
                )
                + compressed[start:]
            )

        def partial(attempt: int, headers: dict[str, str]) -> bytes:
            return (
                response_head(
                    "206 Partial Content", {"Content-Range": f"bytes 0-99/{len(compressed)}", "Content-Length": 100, "Content-Encoding": "gzip"}
                )
                + compressed[:100]
            )

        for client_type in ClientType:
            with self.subTest(client_type=client_type, case="truncated, clean end"):
                with self.assertRaises(HttpContentDecodingError):
                    await _read_reconnect(RawOrigin(truncated), client_type, content_decoding=True)
            with self.subTest(client_type=client_type, case="corrupt"):
                with self.assertRaises(HttpContentDecodingError):
                    await _read_reconnect(RawOrigin(corrupt), client_type, content_decoding=True)
            with self.subTest(client_type=client_type, case="other encoding on resume"):
                with self.assertRaises(HttpRangeError):
                    await _read_reconnect(RawOrigin(other_encoding_on_resume), client_type, content_decoding=True)
            with self.subTest(client_type=client_type, case="206 stays raw"):
                _, headers, body = await _read_reconnect(RawOrigin(partial), client_type, headers={"Range": "bytes=0-99"}, content_decoding=True)
                self.assertEqual((compressed[:100], "gzip"), (body, headers.get("content-encoding")))
            with self.subTest(client_type=client_type, case="HEAD keeps its headers"):
                client = MultiHttpClient(client_type, retry_count=0, connect_timeout=3, read_timeout=3, content_decoding=True)
                await client.init_client()
                head_origin = RawOrigin(
                    lambda attempt, headers: response_head("200 OK", {"Content-Length": len(compressed), "Content-Encoding": "gzip"})
                )
                try:
                    async with head_origin.serve() as base_url, client.reconnect_stream(HttpMethod.HEAD, f"{base_url}/file") as stream:
                        self.assertEqual("gzip", stream.response_headers.get("content-encoding"))
                        self.assertEqual(str(len(compressed)), stream.response_headers.get("content-length"))
                finally:
                    await client.close_client()

    async def test_a_live_reconnect_starts_a_new_decoder_for_the_new_stream(self) -> None:
        """Each live connection is a fresh compressed stream: decoding the second one with the first decoder would fail."""

        def live(attempt: int, headers: dict[str, str]) -> bytes:
            # br, not gzip: a finished gzip decoder would accept a second member, a finished br decoder rejects more input.
            body = brotli.compress(bytes([attempt]) * 5000)
            return response_head("200 OK", {"Content-Encoding": "br", "Connection": "close"}) + body

        for client_type in ClientType:
            with self.subTest(client_type=client_type):
                _, _, body = await _read_reconnect(RawOrigin(live), client_type, live_stream=True, content_decoding=True, stop_after=10000)
                self.assertEqual(bytes([1]) * 5000 + bytes([2]) * 5000, body[:10000])

    async def test_an_httpx_read_timeout_in_the_middle_of_a_body_is_resumed(self) -> None:
        """httpx raises its own ReadTimeout, not TimeoutError: it is a read interruption like the others."""

        async def stalls(attempt: int, headers: dict[str, str]) -> AsyncIterator[bytes]:
            if attempt == 1:
                yield response_head("200 OK", {"Content-Length": len(RECOVERY_BODY)}) + RECOVERY_BODY[:30000]
                await asyncio.sleep(3)
                return
            start = int(headers["range"].removeprefix("bytes=").split("-")[0])
            yield (
                response_head(
                    "206 Partial Content",
                    {"Content-Range": f"bytes {start}-{len(RECOVERY_BODY) - 1}/{len(RECOVERY_BODY)}", "Content-Length": len(RECOVERY_BODY) - start},
                )
                + RECOVERY_BODY[start:]
            )

        origin = RawOrigin(stalls)
        client = MultiHttpClient(ClientType.HTTPX, retry_count=2, retry_backoff_factor=0, connect_timeout=3, read_timeout=0.5)
        await client.init_client()
        try:
            async with origin.serve() as base_url, client.reconnect_stream(HttpMethod.GET, f"{base_url}/file") as stream:
                body = b"".join([piece async for piece in stream.aiter_bytes(8192)])
        finally:
            await client.close_client()
        self.assertEqual(RECOVERY_BODY, body)
        self.assertEqual(2, len(origin.requests))

    async def test_a_clean_end_short_of_the_content_length_is_resumed(self) -> None:
        """A backend that ends a 200 early without an error does not complete it."""

        async def close() -> None:
            """Provide the no-op close required by the stream contract."""

        def scripted(status: int, headers: dict[str, str], body: bytes) -> HttpStreamResponse:
            async def iter_raw() -> AsyncIterator[bytes]:
                yield body

            return HttpStreamResponse(
                status_code=status, url="https://example.test/file", headers=headers, http_version="HTTP/1.1", iter_raw=iter_raw, close=close
            )

        responses = iter(
            [
                scripted(200, {"Content-Length": "100"}, RECOVERY_BODY[:40]),
                scripted(206, {"Content-Range": "bytes 40-99/100", "Content-Length": "60"}, RECOVERY_BODY[40:100]),
            ]
        )
        requests: list[dict[str, str]] = []

        class ScriptedClient:
            parent = SimpleNamespace(
                retry_count=2, retry_backoff_factor=0, no_retry_statuses=[404], timeout_count=0, proxy_url=None, content_decoding=False
            )

            @asynccontextmanager
            async def reconnect_stream(
                self, method: HttpMethod, url: str, live_stream: bool = False, **kwargs: object
            ) -> AsyncIterator[HttpStreamResponse]:
                requests.append(dict(cast(dict[str, str], kwargs["headers"])))
                yield next(responses)

        stream = ReconnectStreamResponse(cast(Any, ScriptedClient()), HttpMethod.GET, "https://example.test/file", headers={})
        await stream.connect()
        body = b"".join([piece async for piece in stream.aiter_bytes()])
        await stream.release()
        self.assertEqual(RECOVERY_BODY[:100], body)
        self.assertEqual("bytes=40-99", requests[1].get("Range"))


if __name__ == "__main__":
    unittest.main()
