"""Authenticate callers that are not users — other services, scripts — by a key from ``web.auth.api_keys``."""

from __future__ import annotations

from hmac import compare_digest
from typing import Any

import oldman.conf as conf
from oldman.utils.crypto import constant_time_equals
from oldman.web.authentication.base import Authentication
from oldman.web.request import bearer_credential, get_arg

API_KEY_METHOD = "api_key"
API_KEY_HEADER = "X-API-Key"


class APIKeyAuthentication:
    """A key from ``web.auth.api_keys`` in the ``X-API-Key`` header.

    A key that opts in is also read from its ``query_param`` or from ``Authorization: Bearer``.
    The caller is not a user: ``request.ctx.user`` stays anonymous and ``request.ctx.auth.caller``
    names the key, which is what ``authenticated_by("api_key", callers=...)`` checks. Every key is
    compared, each in constant time, and a wrong or missing key leaves the request to the next method.
    The client attaches the key on purpose and a browser never does, so the credential is not
    ambient and CSRF protection does not apply.
    """

    name = API_KEY_METHOD

    def __init__(self) -> None:
        keys = conf.settings.web.auth.api_keys
        if not keys:
            raise ValueError("web.auth.authenticators lists 'api_key' but web.auth.api_keys is empty")
        self._keys = tuple((key, Authentication(method=self.name, caller=caller, ambient=False)) for caller, key in keys.items())
        self._secrets = tuple((key.secret, authentication) for key, authentication in self._keys)
        self._reads_bearer = any(key.authorization for key in keys.values())
        self._header_only = not self._reads_bearer and all(key.query_param is None for key in keys.values())

    def authenticate(self, request: Any) -> Authentication | None:
        header_key = request.headers.get(API_KEY_HEADER)
        if self._header_only:
            if header_key is None:
                return None
            try:
                found = None
                for secret, authentication in self._secrets:
                    if compare_digest(header_key, secret):
                        found = authentication
                return found
            except TypeError:
                pass  # compare_digest takes text only when it is ASCII; below it is compared as bytes
        return self._search(request, header_key)

    def _known_by_header(self) -> dict[str, dict[str, Authentication]] | None:
        """The headers a key may come in, with the values ``authenticate`` recognizes in each; None when it looks elsewhere too.

        Bearer 里的 key 不列出值：那个标头里还可能是别人的 token，由 ``authenticate`` 判断。
        """
        if any(key.query_param is not None for key, _ in self._keys):
            return None
        known = {API_KEY_HEADER: dict(self._secrets)}
        return known | {"Authorization": {}} if self._reads_bearer else known

    def _search(self, request: Any, header_key: str | None) -> Authentication | None:
        """Compare every place a key may be read from; of two valid keys the one configured first decides."""
        bearer = bearer_credential(request) if self._reads_bearer else None
        found = None
        for key, authentication in self._keys:
            presented: list[object] = [header_key]
            if key.authorization:
                presented.append(bearer)
            if key.query_param is not None:
                presented.append(get_arg(getattr(request, "args", None), key.query_param))
            matches = [constant_time_equals(value, key.secret) for value in presented if isinstance(value, str) and value]
            if found is None and any(matches):
                found = authentication
        return found


__all__ = ["API_KEY_HEADER", "API_KEY_METHOD", "APIKeyAuthentication"]
