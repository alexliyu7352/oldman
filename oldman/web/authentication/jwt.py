"""Authenticate requests by a bearer access token: a JWT signed with ``web.auth.jwt.secret``.

An access token carries a snapshot of the user it was issued to, so reading it needs no
database. It lives ``web.auth.jwt.access_token_ttl`` seconds; a client renews it with a
refresh token rather than by holding one for long.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from weakref import WeakSet

from oldman_server.credentials import KnownCredentials
from oldman_server.exceptions import ServiceUnavailable
from redis.exceptions import RedisError

import oldman.conf as conf
from oldman.i18n import gettext
from oldman.providers.redis import redis_key
from oldman.providers.redis.merged import MergedReads
from oldman.security import require_user_id
from oldman.security.jwt import JWTError, jwt_decode, jwt_encode
from oldman.web.authentication.base import Authentication, RequestUser
from oldman.web.request import bearer_token

JWT_METHOD = "jwt"
_ALGORITHM = "HS256"
_FLAG_CLAIMS = ("is_staff", "is_superuser")
_TEXT_CLAIMS = ("jti", "username", "display_name")
_TOKEN_HEADER = "Authorization"


@dataclass(frozen=True, slots=True)
class AccessToken:
    """A signed access token and what a client needs to know about it."""

    token: str
    expires_in: int
    claims: Mapping[str, Any]


def _jwt_settings() -> Any:
    settings = conf.settings.web.auth.jwt
    if settings.secret is None:
        raise RuntimeError("web.auth.jwt.secret is not set")
    return settings


def issue_access_token(user: Any, *, role_ids: Iterable[int] = ()) -> AccessToken:
    """Sign an access token for a user who has just proved who they are.

    ``iat`` and ``exp`` come from one clock reading, so the token's lifetime is exactly
    the configured one — verification refuses anything longer. ``jti`` names this token
    alone, which is what revoking one token later needs. ``roles`` carries the ids of the
    roles the user holds, as a session does; permissions are read from them.
    """
    if type(user.id) is not int:
        raise TypeError("an access token needs a user with an integer id")
    if not user.is_active:
        raise ValueError("an inactive user gets no access token")
    settings = _jwt_settings()
    issued_at = int(time.time())
    claims: dict[str, Any] = {
        "sub": str(user.id),
        "iat": issued_at,
        "exp": issued_at + settings.access_token_ttl,
        "jti": uuid.uuid4().hex,
        "username": str(user.username),
        "display_name": str(user.display_name or user.username),
        "is_staff": bool(user.is_staff),
        "is_superuser": bool(user.is_superuser),
        "roles": sorted(set(role_ids)),
    }
    if settings.issuer is not None:
        claims["iss"] = settings.issuer
    if settings.audience is not None:
        claims["aud"] = settings.audience
    return AccessToken(jwt_encode(claims, settings.secret, algorithm=_ALGORITHM), settings.access_token_ttl, claims)


def read_access_token(token: str) -> Mapping[str, Any] | None:
    """The claims of a valid access token, or None for anything else.

    Beyond the signature and expiry the codec checks, every claim ``issue_access_token``
    writes must be there with its type, and the token may not live longer than the
    configured lifetime: a token signed for longer — before the setting was lowered, or
    by anyone else holding the key — is refused.
    """
    settings = _jwt_settings()
    try:
        claims = jwt_decode(token, settings.secret, algorithms=(_ALGORITHM,), audience=settings.audience, issuer=settings.issuer)
    except JWTError:
        return None
    subject, issued_at, expires_at = claims.get("sub"), claims.get("iat"), claims.get("exp")
    if not isinstance(subject, str) or not subject.isdigit():
        return None
    if type(issued_at) is not int or type(expires_at) is not int or expires_at - issued_at > settings.access_token_ttl:
        return None
    if any(type(claims.get(name)) is not bool for name in _FLAG_CLAIMS):
        return None
    if any(not isinstance(claims.get(name), str) for name in _TEXT_CLAIMS) or not claims["jti"]:
        return None
    roles = claims.get("roles")
    if not isinstance(roles, list) or any(type(role_id) is not int for role_id in roles):
        return None
    return claims


def _revoked_before_key(user_id: int) -> str:
    return redis_key("token", "revoked_before", user_id)


def _revoked_access_token_key(jti: str) -> str:
    return redis_key("token", "revoked", jti)


async def revoke_user_tokens(user_id: int) -> None:
    """Refuse every access token and refresh token this user was issued up to now.

    Nothing is kept per token. The user's cutoff time is written, and an access token
    whose ``iat`` is not after it is refused — one issued in the same second included —
    as is a refresh token from a sign-in that is not after it. Not fixed: ``iat`` is whole
    seconds, as JWT has it, so a token issued in the same second as the cutoff is refused too; no
    flow of the framework issues one right after revoking, and a project's own flow waits for the
    next second. The cutoff is kept as long
    as the longer-lived of the two can live; after that every token issued before it has
    expired anyway, so losing the Redis data can revive old tokens for at most one lifetime.

    A service without ``web.auth.jwt.secret`` issues and accepts no tokens, and writes the
    cutoff all the same: an Admin that signs no tokens disables an account or changes its
    password, and the service that does sign them must stop honouring them. Services that
    share users share the security Redis, ``core.namespace`` and the jwt lifetimes - this
    service's lifetimes decide how long the cutoff is kept - so a password changed on any
    one of them reaches all of them.
    """
    require_user_id(user_id)
    settings = conf.settings.web.auth.jwt
    from oldman.web.security.store import security_redis_connection

    connection = await security_redis_connection()
    lifetime = max(settings.access_token_ttl, settings.refresh_token_ttl)
    await connection.set(_revoked_before_key(user_id), int(time.time()), ex=lifetime)
    _forget_checks()


async def revoke_access_token(claims: Mapping[str, Any]) -> None:
    """Refuse this one access token from now on, as signing out of one client does.

    Its ``jti`` is kept until the token would have expired anyway. Unreachable Redis
    answers 503: a sign-out that did not happen must not be reported as done.
    """
    remaining = claims["exp"] - int(time.time())
    if remaining <= 0:
        return
    from oldman.web.security.store import security_redis_connection

    try:
        connection = await security_redis_connection()
        await connection.set(_revoked_access_token_key(claims["jti"]), 1, ex=remaining)
    except RedisError as exc:
        raise ServiceUnavailable(gettext("The access token revocation store is unavailable")) from exc
    _forget_checks()


#: When this process last revoked something; a check that began before it does not count any more.
_last_revocation = float("-inf")
#: The methods that have the server remember tokens.
_remembering: WeakSet[JWTAuthentication] = WeakSet()


def _forget_checks() -> None:
    """Make every token of this worker ask Redis again, once a revocation has been written."""
    global _last_revocation
    _last_revocation = time.monotonic()
    for method in _remembering:
        if method._server_knows is not None:
            method._server_knows.forget()


def _revocation_keys(claims: Mapping[str, Any]) -> tuple[str, str]:
    return _revoked_before_key(int(claims["sub"])), _revoked_access_token_key(claims["jti"])


async def access_token_revoked(claims: Mapping[str, Any]) -> bool:
    """Whether this token was revoked, or the user's tokens were cut off at or after it was issued.

    Both are read in one round trip. Unreachable Redis answers 503, as the session
    middleware does: a revocation that cannot be checked must not be read as "not revoked".
    """
    from oldman.web.security.store import security_redis_connection

    try:
        connection = await security_redis_connection()
        found = await connection.mget(*_revocation_keys(claims))
    except RedisError as exc:
        raise ServiceUnavailable(gettext("The access token revocation store is unavailable")) from exc
    return _says_revoked(claims, found)


def _says_revoked(claims: Mapping[str, Any], found: Sequence[Any]) -> bool:
    """What the values of ``_revocation_keys`` mean for this token."""
    cutoff, revoked = found
    return revoked is not None or (cutoff is not None and claims["iat"] <= int(cutoff))


def user_from_access_token(claims: Mapping[str, Any]) -> RequestUser:
    """The user snapshot an access token carries."""
    return RequestUser(
        id=int(claims["sub"]),
        username=claims["username"],
        display_name=claims["display_name"],
        is_staff=claims["is_staff"],
        is_superuser=claims["is_superuser"],
        role_ids=tuple(claims["roles"]),
    )


class _KnownToken:
    """A token this worker has verified: its signature and claims cannot change, its expiry and revocation can."""

    __slots__ = ("authentication", "checked_at", "expires_at", "remembered_at", "revocation_keys")

    def __init__(self, method: str, claims: Mapping[str, Any]) -> None:
        self.authentication = Authentication(method=method, user=user_from_access_token(claims), ambient=False, claims=claims)
        self.expires_at = claims["exp"]
        self.revocation_keys = _revocation_keys(claims)
        #: When the last check that found it not revoked began.
        self.checked_at = float("-inf")
        #: The check by which the server remembers it.
        self.remembered_at = float("-inf")


class _NotAccepted(Exception):
    """The header holds no valid access token; raised because ``lru_cache`` keeps results and not exceptions."""


class JWTAuthentication:
    """A bearer access token in the ``Authorization`` header.

    A token that is missing, malformed, expired or signed with another key leaves the
    request to the next method, and anonymous at the end: whether that is allowed is the
    permission layer's answer, and an API-key bearer secret meant for another check must
    not be turned away here. The client attaches the header on purpose, so the credential
    is not ambient and CSRF protection does not apply.

    A token is verified once per worker, its expiry on every request. That it is not revoked is
    asked of Redis at most once per ``web.auth.jwt.revocation_check_interval``; the questions of
    requests that arrive together go out in one read. A token that comes again within that time is
    remembered by the server, which answers for it without this method until that time is over or
    the token expires.
    """

    name = JWT_METHOD

    def __init__(self) -> None:
        settings = conf.settings.web.auth.jwt
        if settings.secret is None:
            raise ValueError("web.auth.authenticators lists 'jwt' but web.auth.jwt.secret is not set")
        from oldman.providers.redis import redis_client
        from oldman.web.security.store import security_redis_alias

        # Checked now so a missing alias stops startup; no connection is opened here.
        redis_client.using(security_redis_alias())
        self._known = lru_cache(maxsize=1024)(self._verify)
        self._check_interval = settings.revocation_check_interval
        self._reads = MergedReads(_revocation_store)
        self._server_knows: KnownCredentials | None = None

    def _verify(self, authorization: str) -> _KnownToken:
        """Read one ``Authorization`` header in full; what this accepts is remembered."""
        token = bearer_token(authorization)
        claims = None if token is None else read_access_token(token)
        if claims is None:
            raise _NotAccepted
        return _KnownToken(self.name, claims)

    def authenticate(self, request: Any) -> Authentication | None | Awaitable[Authentication | None]:
        authorization = request.headers.get("authorization")
        if authorization is None:
            return None
        try:
            known = self._known(authorization)
        except _NotAccepted:
            return None
        if time.time() > known.expires_at:
            return None
        if known.checked_at > _last_revocation and time.monotonic() - known.checked_at < self._check_interval:
            if known.remembered_at != known.checked_at and self._server_knows is not None:
                self._remember(self._server_knows, authorization, known)
            return known.authentication
        return self._unless_revoked(known)

    def _known_by_header(self) -> dict[str, dict[str, Authentication]] | None:
        """The header the token comes in; no value is known before its signature has been checked."""
        return {_TOKEN_HEADER: {}}

    def _remember_in(self, server_knows: KnownCredentials) -> None:
        """From now on, tell the server which tokens were found good.

        记住之后，带着这个令牌的请求不再问排在前面的方式，所以它们看哪里都要说得出来（见 ``_known_credentials``）。
        只告诉最后安装它的那个应用；同一个对象先前装过的应用要先忘掉，否则撤销时没有人叫它忘。
        """
        if self._server_knows is not None:
            self._server_knows.forget()
        self._server_knows = server_knows
        _remembering.add(self)

    def _remember(self, server_knows: KnownCredentials, authorization: str, known: _KnownToken) -> None:
        """Let the server answer until Redis has to be asked again or the token expires.

        由问过 Redis 之后的下一个请求来记，而不是问完就记：只来一次的令牌不值得。期限在这时换算成单调时钟，
        所以系统时间之后被拨快时，过期的令牌最多晚一个 ``revocation_check_interval`` 才被拒绝。
        """
        known.remembered_at = known.checked_at
        found = known.authentication
        until = min(known.checked_at + self._check_interval, time.monotonic() + known.expires_at - time.time())
        server_knows.remember(_TOKEN_HEADER, authorization, {"user": found.user, "auth": found}, until, began=known.checked_at)

    async def _unless_revoked(self, known: _KnownToken) -> Authentication | None:
        """Ask Redis. As in ``access_token_revoked``, a store that cannot answer is 503 and never "not revoked"."""
        began = time.monotonic()
        try:
            found = await self._reads.mget(*known.revocation_keys)
        except RedisError as exc:
            raise ServiceUnavailable(gettext("The access token revocation store is unavailable")) from exc
        assert known.authentication.claims is not None
        if _says_revoked(known.authentication.claims, found):
            return None
        known.checked_at = began
        return known.authentication


async def _revocation_store() -> Any:
    from oldman.web.security.store import security_redis_connection

    return await security_redis_connection()


__all__ = [
    "JWT_METHOD",
    "AccessToken",
    "JWTAuthentication",
    "access_token_revoked",
    "issue_access_token",
    "read_access_token",
    "revoke_access_token",
    "revoke_user_tokens",
    "user_from_access_token",
]
