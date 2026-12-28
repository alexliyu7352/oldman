"""Settings schemas for Oldman applications."""

from __future__ import annotations

import base64
import binascii
import copy
import ipaddress
import logging
import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Annotated, Any, Literal, Self, cast
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_validator,
)
from pydantic_settings import SettingsConfigDict

from oldman.conf.base import YamlBaseSettings
from oldman.conf.constants import PROJECT_ROOT
from oldman.i18n.registry import LanguageRegistry, canonical_language_code
from oldman.utils.http import is_plain_site_path


class ConfigModel(BaseModel):
    """Base model for settings sections."""

    model_config = ConfigDict(arbitrary_types_allowed=True)


# 含密字段用这两个别名声明，而不是逐个记得写 repr=False。把"这是机密"放进类型里，
# 新增字段时不写它就不是机密；写了就自动不进 repr。五个含密字段曾经漏标，实测
# 根密钥、SMTP 密码、Redis 连接串都会原样出现在 repr() 和异常里。
Secret = Annotated[str, Field(repr=False)]
OptionalSecret = Annotated[str | None, Field(repr=False)]


class CoreConfig(ConfigModel):
    """Core application config."""

    app_name: str = Field(default="oldman", description="Application name")
    site_name: str | None = Field(
        default=None,
        min_length=1,
        description="The name people see: page brand, error pages, password reset mail. Unset: app_name",
    )
    namespace: str | None = Field(
        default=None,
        description=(
            "Prefix of every Redis key and channel this service uses. Services that share sessions, "
            "tokens or cache set the same value; one that must stay apart sets its own. Unset: app_name"
        ),
    )
    data_dir: Path = Field(default=PROJECT_ROOT / "data", description="Application data directory")
    time_zone: str = Field(default="Asia/Singapore", description="Application time zone")
    id_alphabet: str | None = Field(
        default=None,
        description=(
            "Alphabet that encodes public ids (oldman.utils.hash_ids). Settings sync generates one for a Web service; "
            "every other service that encodes or decodes ids sets the same value. Changing it changes every id already handed out"
        ),
    )
    debug: bool = Field(
        default=False,
        description=(
            "Debug mode for every service: server debug and error details, DEBUG logging when logging.level is null, "
            "SQL echo when database.echo is null, changed templates without a restart when web.template.auto_reload is null, full proxy tracebacks"
        ),
    )

    @field_validator("id_alphabet", mode="before")
    @classmethod
    def validate_id_alphabet(cls, value: object) -> str | None:
        """Blank means not generated yet; a set alphabet must be one Sqids accepts."""
        if value is None:
            return None
        if not isinstance(value, str):
            raise TypeError("core.id_alphabet must be a string")
        normalized = value.strip()
        if not normalized:
            return None
        from sqids import Sqids

        try:
            Sqids(alphabet=normalized)
        except ValueError as exc:
            raise ValueError(f"core.id_alphabet is not a usable alphabet: {exc}") from None
        return normalized

    @field_validator("namespace", mode="before")
    @classmethod
    def validate_namespace(cls, value: object) -> str | None:
        """The namespace is the first segment of every key, so it may not contain the separator."""
        if value is None:
            return None
        if not isinstance(value, str):
            raise TypeError("core.namespace must be a string")
        normalized = value.strip()
        if not normalized:
            return None
        if not _is_namespace(normalized):
            raise ValueError("core.namespace may not contain ':' or whitespace")
        return normalized

    def resolved_site_name(self) -> str:
        """The name shown to people: `site_name`, or `app_name` when it is unset."""
        return self.site_name or self.app_name

    @model_validator(mode="after")
    def validate_namespace_fallback(self) -> CoreConfig:
        """Unset, the namespace is app_name, which then has to be one as well."""
        if self.namespace is None and not _is_namespace(self.app_name):
            raise ValueError(
                f"core.app_name {self.app_name!r} is the Redis namespace while core.namespace is unset, and a namespace "
                "may not be empty or contain ':' or whitespace; set core.namespace"
            )
        return self


def _is_namespace(value: str) -> bool:
    """The first segment of every Redis key: no separator, no whitespace, not empty."""
    return bool(value) and ":" not in value and not any(character.isspace() for character in value)


class LoggingConfig(ConfigModel):
    """Logging level, file location and console color configuration."""

    level: int | None = Field(default=None, description="Logging level; null follows core.debug: DEBUG when it is on, INFO otherwise")
    dir: Path = Field(default=PROJECT_ROOT / "logs", description="Log file directory")
    color: Literal["auto", "always", "never"] = Field(default="auto", description="Console color policy")
    rotate_when: Literal["S", "M", "H", "D", "W0", "W1", "W2", "W3", "W4", "W5", "W6", "midnight"] | None = Field(
        default="D",
        description="Time-based rollover unit; null disables time rotation so that max_bytes can be used instead",
    )
    rotate_interval: int = Field(default=1, gt=0, description="How many rotate_when units between rollovers")
    max_bytes: int = Field(
        default=0,
        ge=0,
        description="Size-based rollover threshold in bytes; only usable when rotate_when is null, 0 disables it",
    )
    backup_count: int = Field(default=3, ge=0, description="How many rotated files to keep")

    @model_validator(mode="after")
    def validate_rotation(self) -> LoggingConfig:
        """Time and size rollover are mutually exclusive, the same rule the handler enforces."""
        if self.rotate_when is not None and self.max_bytes:
            raise ValueError("logging.max_bytes requires logging.rotate_when to be null; the two cannot both rotate")
        return self

    def resolved_level(self, *, debug: bool) -> int:
        """The level to install: the configured one, or DEBUG / INFO by the debug switch."""
        if self.level is not None:
            return self.level
        return logging.DEBUG if debug else logging.INFO

    @field_validator("level", mode="before")
    @classmethod
    def normalize_level(cls, value: object) -> object:
        """Accept legacy level names while retaining the integer runtime contract."""
        if not isinstance(value, str):
            return value

        level = logging.getLevelNamesMapping().get(value.strip().upper())
        return level if level is not None else value


class ProcessConfig(ConfigModel):
    """Process lifecycle config."""

    pid_dir: Path = Field(default=PROJECT_ROOT / "pids", description="Service PID file directory")
    stop_timeout: float = Field(
        default=60,
        gt=0,
        allow_inf_nan=False,
        description="Seconds the stop command waits for a Web or background service before killing its process group",
    )


class CSRFConfig(ConfigModel):
    """Stateless Web CSRF policy."""

    ttl: int = Field(default=3600, gt=0, description="CSRF token lifetime in seconds")
    check_referer: bool = Field(
        default=True,
        description="Enforce same-origin on unsafe requests via Origin (then Referer); reject when both are absent",
    )
    check_url: bool = Field(
        default=False,
        description="Bind each CSRF token to its request path",
    )
    enforce: bool = Field(
        default=False,
        description="Validate every unsafe-method request, exempting handlers marked csrf_exempt",
    )
    cookie_name: str = Field(
        default="csrf_id",
        min_length=1,
        description="Cookie holding an anonymous visitor's random id that CSRF tokens bind to; not csrftoken, which the frontend reads as a token",
    )


class FingerprintRateLimitConfig(ConfigModel):
    """One browser-fingerprint and IP rate-limit rule."""

    window: int = Field(default=60, gt=0, description="Rate-limit window in seconds")
    fp_max: int = Field(
        default=20,
        gt=0,
        description="Maximum requests per fingerprint and window",
    )
    ip_max: int = Field(
        default=40,
        gt=0,
        description="Maximum requests per IP and window",
    )


def _default_fingerprint_rate_limits() -> dict[str, FingerprintRateLimitConfig]:
    """Return independent built-in fingerprint rate-limit rules."""
    return {
        "default": FingerprintRateLimitConfig(),
        "/api/login": FingerprintRateLimitConfig(
            window=300,
            fp_max=5,
            ip_max=10,
        ),
    }


class FingerprintSecurityConfig(ConfigModel):
    """Browser fingerprint encryption and anomaly policy.

    Opt-in: nothing enforces a fingerprint until a route asks for it with
    `@fingerprint_required()`. The key below is shared with the browser, so this raises
    the cost of scripted abuse - it is not an authentication boundary.
    """

    enabled: bool = Field(
        default=False,
        description="Enable browser fingerprint checks; routes still opt in individually",
    )
    aes_secret_key: OptionalSecret = Field(
        default=None,
        description="Base64-encoded 32-byte key shared with the browser",
    )
    timestamp_max_diff: int = Field(
        default=300 * 1000,
        gt=0,
        description="Maximum accepted browser timestamp difference in milliseconds",
    )
    rate_limits: dict[str, FingerprintRateLimitConfig] = Field(
        default_factory=_default_fingerprint_rate_limits,
        description="Endpoint-specific fingerprint and IP rate-limit rules",
    )
    max_fingerprints_per_ip: int = Field(
        default=5,
        gt=0,
        description="Maximum fingerprints associated with one IP",
    )
    max_ips_per_fingerprint: int = Field(
        default=3,
        gt=0,
        description="Maximum IPs associated with one fingerprint",
    )
    blacklist_threshold: int = Field(
        default=5,
        gt=0,
        description="Violations required before automatic blocking",
    )
    blacklist_duration: int = Field(
        default=3600,
        gt=0,
        description="Automatic blacklist duration in seconds",
    )
    violation_ttl: int = Field(
        default=3600,
        gt=0,
        description="Violation counter lifetime in seconds",
    )

    @field_validator("aes_secret_key", mode="before")
    @classmethod
    def validate_aes_secret_key(cls, value: object) -> str | None:
        """Allow settings tools to fill blanks and validate configured AES-256 keys."""
        if value is None:
            return None
        if not isinstance(value, str):
            raise TypeError("web.security.fingerprint.aes_secret_key must be a string")
        normalized = value.strip()
        if not normalized:
            return None
        try:
            decoded = base64.b64decode(normalized, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("web.security.fingerprint.aes_secret_key must be valid base64") from None
        if len(decoded) != 32:
            raise ValueError("web.security.fingerprint.aes_secret_key must encode exactly 32 bytes")
        return normalized

    @model_validator(mode="after")
    def validate_default_rate_limit(self) -> FingerprintSecurityConfig:
        """Require the fallback rule consumed by every unspecified endpoint."""
        if "default" not in self.rate_limits:
            raise ValueError("web.security.fingerprint.rate_limits must define 'default'")
        return self


class WebSecurityConfig(ConfigModel):
    """Central Web signing, CSRF, and browser-fingerprint settings."""

    secret_key: OptionalSecret = Field(
        default=None,
        description="Server-only root key for purpose-separated Web secrets",
    )
    csrf: CSRFConfig = Field(
        default_factory=CSRFConfig,
        description="Stateless CSRF policy",
    )
    fingerprint: FingerprintSecurityConfig = Field(
        default_factory=FingerprintSecurityConfig,
        description="Browser fingerprint security policy",
    )

    @field_validator("secret_key", mode="before")
    @classmethod
    def validate_secret_key(cls, value: object) -> str | None:
        """Allow settings tools to fill blanks and reject weak configured roots."""
        if value is None:
            return None
        if not isinstance(value, str):
            raise TypeError("web.security.secret_key must be a string")
        normalized = value.strip()
        if not normalized:
            return None
        if len(normalized) < 32:
            raise ValueError("web.security.secret_key must contain at least 32 characters")
        return normalized


class SessionConfig(ConfigModel):
    """Optional Redis-backed Web session configuration."""

    enabled: bool = Field(default=False, description="Install Web session middleware")
    redis_alias: str = Field(default="SESSION", min_length=1, description="Named Redis connection used by sessions")
    expiry: int = Field(
        default=60 * 60 * 12,
        gt=0,
        description="Session lifetime in seconds for an ordinary login (the user did not ask to be remembered)",
    )
    remember_expiry: int = Field(
        default=60 * 60 * 24 * 30,
        gt=0,
        description="Session lifetime in seconds when the user ticks 'Remember me' at login",
    )
    cookie_name: str = Field(default="session_id", min_length=1, description="Browser session cookie name")
    cookie_domain: str | None = Field(default=None, description="Optional browser session cookie domain")
    cookie_httponly: bool = Field(default=True, description="Hide the session cookie from browser scripts")
    cookie_secure: bool = Field(default=False, description="Restrict the session cookie to HTTPS")
    cookie_samesite: Literal["Lax", "Strict", "None"] | None = Field(
        default="Lax",
        description="Browser SameSite policy for the session cookie",
    )


class SSEConfig(ConfigModel):
    """Optional distributed browser event configuration."""

    enabled: bool = Field(default=False, description="Enable Redis-backed distributed SSE delivery")
    redis_alias: str = Field(default="SSE", min_length=1, description="Named Redis connection used by SSE")
    heartbeat_interval: float = Field(default=15.0, gt=0, description="Idle heartbeat interval in seconds")
    session_check_interval: float = Field(
        default=30.0,
        gt=0,
        description="Authenticated session validation interval in seconds",
    )
    queue_size: int = Field(default=100, gt=0, description="Default bounded SSE connection queue size")
    max_message_size: int = Field(default=65536, gt=0, description="Maximum encoded Redis event size in bytes")


def _plain_site_path(value: str, setting: str) -> str:
    """A same-site absolute path without query or fragment: routes are registered at it and browsers sent to it."""
    if not is_plain_site_path(value):
        raise ValueError(f"{setting} must be a same-site path such as /login, without a query or fragment")
    return value


class TemplateConfig(ConfigModel):
    """Template config."""

    dir: Path = Field(default=PROJECT_ROOT / "templates", description="Server-rendered template directory")
    auto_reload: bool | None = Field(
        default=None,
        description="Look at the template files again on every render, so a change shows without a restart; null: when core.debug is on or in the Vite development mode",
    )


class StaticConfig(ConfigModel):
    """Static assets config."""

    dir: Path = Field(default=PROJECT_ROOT / "static", description="Static source directory")
    root: str = Field(default=str(PROJECT_ROOT / "static"), description="Static file root")
    url: str = Field(default="/static/", description="Static URL prefix")


class I18nLanguageConfig(ConfigModel):
    """Optional user overrides for one canonical language definition."""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")

    aliases: list[str] = Field(default_factory=list, description="Accepted BCP 47 language aliases")
    name: str = Field(default="", description="Language menu display name override")
    flag: str = Field(default="", description="Language menu flag asset override")

    @field_validator("aliases")
    @classmethod
    def normalize_aliases(cls, value: list[str]) -> list[str]:
        """Validate and canonicalize explicitly configured aliases."""
        normalized = [canonical_language_code(alias) for alias in value]
        if len(normalized) != len(set(normalized)):
            raise ValueError("i18n language aliases must not contain duplicates")
        return normalized

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        """Reject an explicitly blank display name."""
        if not value.strip():
            raise ValueError("i18n language name must not be blank")
        return value.strip()


def _default_i18n_languages() -> dict[str, I18nLanguageConfig]:
    """Return the minimal standalone language definition."""
    return {"en": I18nLanguageConfig()}


class I18nConfig(ConfigModel):
    """Internationalization config."""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")

    use_i18n: bool = Field(default=False, description="Enable internationalization")
    use_i18n_path: bool = Field(default=False, description="Enable language-prefixed routes")
    default_language: str = Field(default="en", description="Default language code")
    languages: dict[str, I18nLanguageConfig] = Field(
        default_factory=_default_i18n_languages,
        description="Canonical project language definitions",
    )
    preference_url: str = Field(
        default="/preferences/language",
        description="Endpoint the browser posts a visitor's language choice to after switching",
    )
    cookie_name: str = Field(
        default="preferred_language",
        min_length=1,
        description="Cookie remembering a visitor's language choice; only the preference endpoint writes it",
    )
    cookie_max_age: int = Field(default=365 * 24 * 60 * 60, gt=0, description="Lifetime of the language cookie in seconds")

    @field_validator("preference_url")
    @classmethod
    def validate_preference_url(cls, value: str) -> str:
        """The browser posts here from any page, signed in or not."""
        return _plain_site_path(value, "i18n.preference_url")

    @field_validator("languages", mode="before")
    @classmethod
    def normalize_language_keys(cls, value: object) -> object:
        """Normalize configured canonical codes before building child models."""
        if not isinstance(value, Mapping):
            return value

        normalized: dict[str, object] = {}
        for raw_code, config in value.items():
            code = canonical_language_code(str(raw_code))
            if code in normalized:
                raise ValueError(f"i18n.languages contains duplicate canonical code {code!r}")
            normalized[code] = config
        return normalized

    @field_validator("default_language", mode="before")
    @classmethod
    def normalize_default_language(cls, value: object) -> str:
        """Require one standard language tag before resolving project aliases."""
        if not isinstance(value, str):
            raise TypeError("i18n.default_language must be a string")
        return canonical_language_code(value)

    @field_serializer("languages")
    def serialize_language_overrides(
        self,
        languages: dict[str, I18nLanguageConfig],
    ) -> dict[str, dict[str, object]]:
        """Preserve compact user overrides instead of materializing runtime defaults."""
        return {code: language.model_dump(mode="json", exclude_unset=True) for code, language in languages.items()}

    @model_validator(mode="after")
    def validate_language_contract(self) -> I18nConfig:
        """Resolve the default language and reject ambiguous project aliases."""
        if self.use_i18n_path and not self.use_i18n:
            raise ValueError("i18n.use_i18n_path requires i18n.use_i18n=true")
        if self.use_i18n and not self.languages:
            raise ValueError("i18n.languages must not be empty when i18n is enabled")

        registry = LanguageRegistry(self.languages)
        resolved_default = registry.resolve(self.default_language)
        if resolved_default:
            self.default_language = resolved_default
        elif self.use_i18n:
            raise ValueError("i18n.default_language must resolve to one entry in i18n.languages")
        return self


class DatabaseConfig(ConfigModel):
    """Database config."""

    url: OptionalSecret = Field(default=None, description="SQLAlchemy async database URL, which routinely carries a password")
    echo: bool | None = Field(default=None, description="Override SQLAlchemy engine echo; null follows core.debug")
    enable_sql_logging: bool = Field(default=False, description="Enable SQL query tracking and performance summaries")
    cache_pool_size: int = Field(
        default=5,
        gt=0,
        description="Connections in the model cache's own pool, opened on the first cache miss; each process may hold this many more database connections",
    )
    cache_pool_timeout: float = Field(
        default=1.0,
        gt=0,
        description="Seconds a model cache miss waits for a cache pool connection before reading through the caller's session without caching",
    )


class RedisConnectionConfig(ConfigModel):
    """One named Redis connection and its redis-py pool options."""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="allow", hide_input_in_errors=True)

    redis_url: Secret = Field(
        min_length=1,
        description="Redis connection URL: redis://host:port/db over TCP (default), rediss://... for TLS, or unix:///path/to/redis.sock?db=N for a unix socket",
    )
    decode_responses: bool = Field(default=True, description="Decode Redis responses to strings")
    max_connections: int = Field(default=1024, gt=0, description="Maximum Redis connection pool size")
    health_check_interval: int = Field(default=30, ge=0, description="Redis connection health-check interval")
    retry_attempts: int = Field(default=3, ge=0, description="Redis connection retry attempts")
    retry_on_timeout: bool = Field(default=True, description="Retry Redis operations that time out")
    protocol: int = Field(default=2, ge=2, le=3, description="Redis RESP protocol version")
    backoff_base: float = Field(default=0.1, ge=0, description="Redis retry exponential-backoff base")
    backoff_cap: float = Field(default=2.0, ge=0, description="Redis retry exponential-backoff cap")
    socket_keepalive: bool = Field(default=True, description="Enable TCP keepalive for Redis TCP connections")
    socket_keepalive_idle: int = Field(default=60, gt=0, description="TCP keepalive idle time")
    socket_keepalive_interval: int = Field(default=10, gt=0, description="TCP keepalive probe interval")
    socket_keepalive_count: int = Field(default=3, gt=0, description="TCP keepalive probe count")
    __pydantic_extra__: dict[str, Any] = Field(init=False)  # pyrefly: ignore[bad-override-mutable-attribute] -- pydantic's documented way to type extra fields

    @field_validator("redis_url")
    @classmethod
    def validate_redis_url(cls, value: str) -> str:
        """Reject blank Redis URLs while retaining the configured value."""
        if not value.strip():
            raise ValueError("redis_url must not be blank")
        return value

    @model_validator(mode="after")
    def validate_connection_options(self) -> RedisConnectionConfig:
        """Allow only prefixed redis-py extensions without duplicate meanings."""
        declared_fields = set(type(self).model_fields) | {
            "connection_pool",
            "retry",
            "socket_keepalive_options",
            "url",
        }
        for field_name in self.__pydantic_extra__ or {}:
            if not field_name.startswith("connection_") or field_name == "connection_":
                raise ValueError(f"unknown Redis option {field_name!r}; redis-py extensions require a connection_ prefix")
            option_name = field_name.removeprefix("connection_")
            if option_name in declared_fields:
                raise ValueError(f"connection option {option_name!r} duplicates the declared {option_name!r} field")
        return self

    @property
    def connection_options(self) -> dict[str, Any]:
        """Return redis-py extension options without their settings prefix."""
        return {field_name.removeprefix("connection_"): value for field_name, value in (self.__pydantic_extra__ or {}).items()}

    def client_options(self, *, decode_responses: bool | None = None) -> dict[str, Any]:
        """Return constructor options for the concrete async Redis client."""
        values = self.model_dump()
        if decode_responses is not None:
            values["decode_responses"] = decode_responses
        return values


# TCP by default: a unix socket is off in stock Redis and its path differs between distributions and
# versions, so a socket default only works after someone edits both Redis and this file. The unix://
# form stays supported for anyone who has enabled it.
_BUILTIN_REDIS_CONNECTIONS: dict[str, dict[str, str]] = {
    "DEFAULT": {"redis_url": "redis://localhost:6379/3"},
    "CACHE": {"redis_url": "redis://localhost:6379/2"},
    "SESSION": {"redis_url": "redis://localhost:6379/5"},
}


def _default_redis_connection(name: str) -> RedisConnectionConfig:
    """Build one independent built-in Redis connection config."""
    return RedisConnectionConfig.model_validate(copy.deepcopy(_BUILTIN_REDIS_CONNECTIONS[name]))


class RedisConfig(ConfigModel, Mapping[str, RedisConnectionConfig]):
    """Case-sensitive mapping of named Redis connection configs."""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="allow")

    DEFAULT: RedisConnectionConfig = Field(
        default_factory=lambda: _default_redis_connection("DEFAULT"),
        description="Default Redis connection",
    )
    CACHE: RedisConnectionConfig = Field(
        default_factory=lambda: _default_redis_connection("CACHE"),
        description="Redis connection used by the Redis cache backend",
    )
    SESSION: RedisConnectionConfig = Field(
        default_factory=lambda: _default_redis_connection("SESSION"),
        description="Redis connection used by Web sessions",
    )
    __pydantic_extra__: dict[str, RedisConnectionConfig] = Field(init=False)  # pyrefly: ignore[bad-override-mutable-attribute] -- pydantic's documented way to type extra fields

    @model_validator(mode="before")
    @classmethod
    def merge_builtin_connections(cls, value: Any) -> Any:
        """Merge partial built-in aliases without inventing URLs for custom aliases."""
        if isinstance(value, cls) or not isinstance(value, Mapping):
            return value
        merged = copy.deepcopy(dict(value))
        for name, defaults in _BUILTIN_REDIS_CONNECTIONS.items():
            configured = merged.get(name)
            if isinstance(configured, Mapping):
                merged[name] = {**copy.deepcopy(defaults), **copy.deepcopy(dict(configured))}
        return merged

    @model_validator(mode="after")
    def validate_connection_names(self) -> RedisConfig:
        """Reject empty custom connection names."""
        for name in self.__pydantic_extra__ or {}:
            if not name.strip():
                raise ValueError("Redis connection names must not be blank")
        return self

    def __getitem__(self, name: str) -> RedisConnectionConfig:
        if name in type(self).model_fields:
            return cast(RedisConnectionConfig, getattr(self, name))
        try:
            return (self.__pydantic_extra__ or {})[name]
        except KeyError:
            raise KeyError(name) from None

    def __iter__(self) -> Iterator[str]:  # pyrefly: ignore[bad-override] -- a Mapping of aliases: keys, not BaseModel's (name, value) pairs
        yield from type(self).model_fields
        yield from self.__pydantic_extra__ or {}

    def __len__(self) -> int:
        return len(type(self).model_fields) + len(self.__pydantic_extra__ or {})


class RedisCacheConfig(ConfigModel):
    """Configuration for the Redis-backed cache implementation."""

    client: str = Field(default="CACHE", min_length=1, description="Named Redis client used by the cache")
    serializer: str = Field(default="pickle", min_length=1, description="Redis cache serializer name")


class NATSConnectionConfig(ConfigModel):
    """One native NATS connection; validation never reads certificates or connects."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    nats_url: Secret = Field(min_length=1, description="NATS URL, optionally containing encoded credentials")
    connect_timeout: float = Field(default=2, gt=0, allow_inf_nan=False, description="NATS connection attempt timeout in seconds")
    reconnect_time_wait: float = Field(default=2, gt=0, allow_inf_nan=False, description="Delay between native NATS reconnect attempts")
    tls_ca_file: Path | None = Field(default=None, description="Trusted NATS server CA file; null uses system trust")
    tls_cert_file: Path | None = Field(default=None, description="Optional client certificate for mutual TLS")
    tls_key_file: Path | None = Field(default=None, description="Private key paired with the client certificate")
    credentials_file: Path | None = Field(default=None, description="NATS .creds identity file, exclusive with URL credentials")

    @model_validator(mode="after")
    def validate_connection(self) -> NATSConnectionConfig:
        """Reject ambiguous endpoints and authentication without exposing secrets."""
        try:
            endpoint = urlsplit(self.nats_url)
            port = endpoint.port
        except ValueError:
            raise ValueError("invalid nats_url endpoint") from None
        if (
            self.nats_url != self.nats_url.strip()
            or any(character.isspace() for character in self.nats_url)
            or endpoint.scheme not in {"nats", "tls"}
            or not endpoint.hostname
            or port == 0
            or endpoint.path not in {"", "/"}
            or endpoint.query
            or endpoint.fragment
        ):
            raise ValueError("nats_url must be a nats:// or tls:// host URL without query or fragment")
        if (self.tls_cert_file is None) != (self.tls_key_file is None):
            raise ValueError("tls_cert_file and tls_key_file must be configured together")
        if self.credentials_file is not None and endpoint.username is not None:
            raise ValueError("credentials_file cannot be combined with URL credentials")
        return self


class NATSConfig(ConfigModel, Mapping[str, NATSConnectionConfig]):
    """Case-sensitive named NATS connections, matching the Redis mapping convention."""

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    DEFAULT: NATSConnectionConfig = Field(
        default_factory=lambda: NATSConnectionConfig(nats_url="nats://localhost:4222"),
        description="Default NATS connection",
    )
    __pydantic_extra__: dict[str, NATSConnectionConfig] = Field(init=False)  # pyrefly: ignore[bad-override-mutable-attribute] -- pydantic's documented way to type extra fields

    @model_validator(mode="before")
    @classmethod
    def merge_default_connection(cls, value: Any) -> Any:
        """Retain the built-in URL when only DEFAULT connection options are supplied."""
        if isinstance(value, Mapping) and isinstance(value.get("DEFAULT"), Mapping):
            return {**value, "DEFAULT": {"nats_url": "nats://localhost:4222", **value["DEFAULT"]}}
        return value

    @model_validator(mode="after")
    def validate_connection_names(self) -> NATSConfig:
        """Reject blank aliases without silently normalizing deployment names."""
        if any(not name.strip() for name in self.__pydantic_extra__ or {}):
            raise ValueError("NATS connection names must not be blank")
        return self

    def __getitem__(self, name: str) -> NATSConnectionConfig:
        """Resolve a declared or custom alias without creating a connection."""
        if name in type(self).model_fields:
            return cast(NATSConnectionConfig, getattr(self, name))
        try:
            return (self.__pydantic_extra__ or {})[name]
        except KeyError:
            raise KeyError(name) from None

    def __iter__(self) -> Iterator[str]:  # pyrefly: ignore[bad-override] -- a Mapping of aliases: keys, not BaseModel's (name, value) pairs
        """Enumerate built-in and explicitly supplied aliases."""
        yield from type(self).model_fields
        yield from self.__pydantic_extra__ or {}

    def __len__(self) -> int:
        """Return the number of independently configured endpoints."""
        return len(type(self).model_fields) + len(self.__pydantic_extra__ or {})


class NATSBusConfig(ConfigModel):
    """Core event/RPC lifecycle, independent of named transports and Taskiq."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=False, description="Enable the process-local event/RPC connection")
    nats_alias: str = Field(default="DEFAULT", min_length=1, description="Named NATS connection for events and RPC")
    consume: bool = Field(default=False, description="Receive App events in a long-running Web or Simple service")
    namespace: str | None = Field(default=None, description="Shared project/environment namespace; required when enabled")
    peer_id: str | None = Field(default=None, description="Explicit local identity for directed subscriptions and source headers")
    serializer_mode: Literal["msgpack", "msgspec_json"] = Field(default="msgpack", description="Bytes codec agreed by both ends")
    startup_timeout: float = Field(default=30, gt=0, allow_inf_nan=False, description="Total seconds allowed to establish the sending connection")
    graceful_timeout: float = Field(
        default=10, gt=0, allow_inf_nan=False, description="Shared normal-completion wait for active handlers at shutdown"
    )

    @field_validator("namespace", "peer_id")
    @classmethod
    def validate_address_name(cls, value: str | None) -> str | None:
        """Keep explicit identities intact; absent is different from an invalid name."""
        if value is not None and re.fullmatch(r"[A-Za-z0-9_-]+", value) is None:
            raise ValueError("NATS bus names must contain only ASCII letters, digits, underscores or hyphens")
        return value

    @model_validator(mode="after")
    def validate_enabled_namespace(self) -> NATSBusConfig:
        """Disabled services may retain receive settings without opening facilities."""
        if self.enabled and self.namespace is None:
            raise ValueError("nats_bus.namespace is required when NATS bus is enabled")
        return self


def validate_taskiq_name(value: str) -> str:
    """Keep each task namespace/queue a single safe NATS subject component."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("Taskiq names must contain only ASCII letters, digits, underscores or hyphens")
    return value


class TaskiqConfig(ConfigModel):
    """Distributed task limits, separate from fixed local Worker configuration."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=False, description="Explicitly enable Taskiq for this service")
    namespace: str | None = Field(default=None, description="Shared task namespace; required when enabled")
    nats_alias: str = Field(default="DEFAULT", min_length=1, description="Named NATS connection for task transport")
    redis_alias: str = Field(default="DEFAULT", min_length=1, description="Named Redis connection for results and schedules")
    consume_queues: list[str] = Field(
        default_factory=lambda: ["default"],
        min_length=1,
        description="Worker only, a web or API service ignores it: the queues this worker's execution processes consume",
    )
    workers: int = Field(default=2, gt=0, description="Worker only: number of task execution processes")
    max_async_tasks: int = Field(default=100, gt=0, description="Worker only: concurrent tasks per process, shared by all queues")
    max_prefetch: int = Field(default=0, ge=0, description="Worker only: extra Receiver admission slots beyond max_async_tasks; zero adds none")
    startup_timeout: float = Field(default=30, gt=0, allow_inf_nan=False, description="Total seconds allowed for one initialization attempt")
    startup_attempts: int = Field(default=3, gt=0, description="Initial attempts per execution position, including the first")
    shutdown_timeout: float = Field(default=5, gt=0, allow_inf_nan=False, description="Resource cleanup budget in seconds, after business work")
    stop_timeout: float = Field(default=60, gt=0, allow_inf_nan=False, description="Total service stop deadline before killing its process group")
    ack_wait: float = Field(
        default=60, gt=0, allow_inf_nan=False, description="Worker only: consumer acknowledgement wait; renewal runs every third of this interval"
    )
    publish_timeout: float = Field(default=5, gt=0, allow_inf_nan=False, description="One publish confirmation or broadcast flush timeout")
    ack_timeout: float = Field(default=5, gt=0, allow_inf_nan=False, description="Worker only: one acknowledged completion timeout")
    duplicate_window: float = Field(default=120, gt=0, allow_inf_nan=False, description="Stream publish-deduplication window in seconds")
    result_ex_time: int = Field(default=86400, gt=0, description="Result retention in seconds from its write, not its last read")
    stream_max_bytes: int = Field(default=-1, description="Stream byte limit; -1 uses the server/account capacity")
    stream_replicas: Literal[1, 3, 5] = Field(default=1, description="JetStream replicas; the deployment must provide enough nodes")
    max_ack_pending: int = Field(default=1000, gt=0, description="Worker only: unacknowledged tasks across all consumers of one queue")
    schedule_update_interval: int = Field(default=5, gt=0, description="Scheduler only: seconds between native schedule-source refreshes")

    @field_validator("namespace")
    @classmethod
    def validate_namespace(cls, value: str | None) -> str | None:
        """An omitted disabled namespace is valid; supplied names are always checked."""
        return validate_taskiq_name(value) if value is not None else None

    @field_validator("consume_queues")
    @classmethod
    def validate_queues(cls, values: list[str]) -> list[str]:
        """One subscription per queue; preserve the operator's exact queue names."""
        for value in values:
            validate_taskiq_name(value)
        if len(values) != len(set(values)):
            raise ValueError("consume_queues must not contain duplicate queues")
        return values

    @model_validator(mode="after")
    def validate_limits(self) -> TaskiqConfig:
        """Check related values without contacting a task service."""
        if self.enabled and self.namespace is None:
            raise ValueError("taskiq.namespace is required when Taskiq is enabled")
        if self.stream_max_bytes != -1 and self.stream_max_bytes <= 0:
            raise ValueError("stream_max_bytes must be -1 or a positive byte limit")
        if self.duplicate_window < 2 * self.publish_timeout:
            raise ValueError("duplicate_window must cover two publish_timeout intervals")
        return self


class HttpClientConfig(ConfigModel):
    """HTTP client config."""

    max_connections: int = Field(default=300, description="Maximum HTTP connection pool size")
    user_agent: str = Field(default="okhttp/3.8.7", description="Default outbound HTTP user agent")


class StorageBackendConfig(ConfigModel):
    """One importable storage backend and its backend-specific options."""

    backend: str = Field(description="Dotted import path of the storage backend")
    options: dict[str, Any] = Field(default_factory=dict, description="Storage backend options")

    @field_validator("backend")
    @classmethod
    def validate_backend_path(cls, value: str) -> str:
        """Strip and validate a module attribute import path."""
        normalized = value.strip()
        segments = normalized.split(".")
        if len(segments) < 2 or not all(segment.isidentifier() for segment in segments):
            raise ValueError("storage backend must be a dotted import path")
        return normalized


def _default_storage_backend() -> StorageBackendConfig:
    """Build an independent filesystem-backed default storage config."""
    return StorageBackendConfig(
        backend="oldman.storage.backends.filesystem.FileSystemStorage",
        options={"location": PROJECT_ROOT / "media"},
    )


class StoragesConfig(ConfigModel, Mapping[str, StorageBackendConfig]):
    """Mapping of the default storage and dynamically named storage aliases."""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="allow")

    default: StorageBackendConfig = Field(
        default_factory=_default_storage_backend,
        description="Default file storage backend",
    )
    __pydantic_extra__: dict[str, StorageBackendConfig] = Field(init=False)  # pyrefly: ignore[bad-override-mutable-attribute] -- pydantic's documented way to type extra fields

    @model_validator(mode="after")
    def validate_storage_aliases(self) -> StoragesConfig:
        """Reject blank aliases and the reserved in-memory backend alias."""
        for name in self.__pydantic_extra__ or {}:
            if not name.strip():
                raise ValueError("storage aliases must not be blank")
            if name.strip() == "memory":
                raise ValueError("storage alias 'memory' is reserved")
        return self

    def __getitem__(self, name: str) -> StorageBackendConfig:
        if name in type(self).model_fields:
            return cast(StorageBackendConfig, getattr(self, name))
        try:
            return (self.__pydantic_extra__ or {})[name]
        except KeyError:
            raise KeyError(name) from None

    def __iter__(self) -> Iterator[str]:  # pyrefly: ignore[bad-override] -- a Mapping of aliases: keys, not BaseModel's (name, value) pairs
        yield from type(self).model_fields
        yield from self.__pydantic_extra__ or {}

    def __len__(self) -> int:
        return len(type(self).model_fields) + len(self.__pydantic_extra__ or {})


class MediaConfig(ConfigModel):
    """Media storage and URL config."""

    storage: str = Field(default="default", description="Named storage used for media files")
    url: str = Field(default="/media/", description="Media URL prefix")


class ProxyConfig(ConfigModel):
    """Media proxy runtime config."""

    connect_timeout: int = Field(default=5, description="Proxy connection timeout in seconds")
    read_timeout: int = Field(default=10, description="Proxy read timeout in seconds")


class SMTPMailConfig(ConfigModel):
    """Transport settings for the SMTP mail backend."""

    host: str = Field(default="localhost", min_length=1, description="SMTP server host name or address")
    port: int = Field(default=25, ge=1, le=65535, description="SMTP server port")
    username: str | None = Field(default=None, description="SMTP login user; None sends without authentication")
    password: OptionalSecret = Field(default=None, description="SMTP login password")
    use_tls: bool = Field(default=False, description="Upgrade the connection with STARTTLS after connecting (usually port 587)")
    use_ssl: bool = Field(default=False, description="Open an implicit TLS connection (usually port 465)")
    timeout: float = Field(default=10.0, gt=0, description="Connection and command timeout in seconds")
    local_hostname: str | None = Field(default=None, description="Host name announced in EHLO; None uses the local host name")

    @model_validator(mode="after")
    def validate_tls_mode(self) -> Self:
        """STARTTLS and implicit TLS are two different handshakes; pick one."""
        if self.use_tls and self.use_ssl:
            raise ValueError("mail.smtp.use_tls and mail.smtp.use_ssl are mutually exclusive")
        return self


class MailConfig(ConfigModel):
    """Outgoing mail settings shared by Web and task processes."""

    backend: str = Field(
        default="oldman.mail.backends.console.ConsoleEmailBackend",
        description="Dotted import path of the mail backend (console prints, smtp sends, filebased writes .eml files, locmem collects for tests, dummy discards)",
    )
    default_from_email: str = Field(default="webmaster@localhost", min_length=1, description="Sender used when a message names none")
    subject_prefix: str = Field(default="[Oldman] ", description="Prefix put in front of subjects sent through mail_admins()")
    admins: list[str] = Field(default_factory=list, description="Recipients of mail_admins()")
    file_path: str | None = Field(default=None, description="Directory the filebased backend writes .eml files into")
    smtp: SMTPMailConfig = Field(default_factory=SMTPMailConfig, description="SMTP transport settings")

    @field_validator("backend")
    @classmethod
    def validate_backend_path(cls, value: str) -> str:
        """Backends are imported lazily, so at least the path shape is checked here."""
        segments = value.split(".")
        if len(segments) < 2 or not all(segment.isidentifier() for segment in segments):
            raise ValueError("mail backend must be a dotted import path")
        return value


class FrontendConfig(ConfigModel):
    """Frontend build and dev-server config."""

    vite_dev_server_url: str = Field(default="http://localhost:5173", description="Vite development server URL")


class MessagesConfig(ConfigModel):
    """Cookie-backed one-time Web message configuration."""

    enabled: bool = Field(default=False, description="Install one-time Web messages")


class JWTConfig(ConfigModel):
    """Bearer access tokens: signed JWTs a client sends in the Authorization header."""

    secret: OptionalSecret = Field(
        default=None,
        description=(
            "HMAC key the tokens are signed with, apart from web.security.secret_key; services that "
            "accept each other's tokens share it. Required when web.auth.authenticators lists jwt"
        ),
    )
    access_token_ttl: int = Field(default=900, gt=0, description="Access token lifetime in seconds")
    refresh_token_ttl: int = Field(
        default=60 * 60 * 24 * 7,
        gt=0,
        description="Refresh token lifetime in seconds, counted again from every refresh: a client that refreshes within it stays signed in",
    )
    revocation_check_interval: float = Field(
        default=1.0,
        ge=0,
        description=(
            "Seconds a worker goes on trusting that a token it has just checked is not revoked. A revocation takes effect "
            "at once in the worker that makes it and within this time in the others; 0 asks Redis on every request"
        ),
    )
    issuer: str | None = Field(default=None, description="Written to the iss claim and required in it when set")
    audience: str | None = Field(default=None, description="Written to the aud claim and required in it when set")

    @field_validator("secret", mode="before")
    @classmethod
    def validate_secret(cls, value: object) -> str | None:
        """A short HMAC key can be brute-forced offline from any one token."""
        if value is None:
            return None
        if not isinstance(value, str):
            raise TypeError("web.auth.jwt.secret must be a string")
        normalized = value.strip()
        if not normalized:
            return None
        if len(normalized) < 32:
            raise ValueError("web.auth.jwt.secret must contain at least 32 characters")
        return normalized


class APIKeyConfig(ConfigModel):
    """One named key the api_key method accepts from callers that are not users: other services, scripts."""

    secret: str = Field(repr=False, description="The key itself; a caller sends it in the X-API-Key header")
    query_param: str | None = Field(
        default=None,
        description="Also read the key from this query parameter; access logs, browser history and Referer headers then see it",
    )
    authorization: bool = Field(default=False, description="Also accept the key as Authorization: Bearer <key>")

    @field_validator("secret", mode="before")
    @classmethod
    def validate_secret(cls, value: object) -> str:
        """An empty key would let every caller that sends nothing match it."""
        if not isinstance(value, str) or not value.strip():
            raise ValueError("an API key needs a non-empty secret")
        return value.strip()

    @field_validator("query_param", mode="before")
    @classmethod
    def validate_query_param(cls, value: object) -> str | None:
        """Blank means header only."""
        if value is None:
            return None
        if not isinstance(value, str):
            raise TypeError("query_param must be a string")
        return value.strip() or None


class HTTPBasicConfig(ConfigModel):
    """Fixed accounts the http_basic method accepts: tools and machines that speak HTTP Basic."""

    realm: str = Field(default="oldman", description="Named by the browser's sign-in prompt; sent in WWW-Authenticate")
    accounts: dict[str, str] = Field(
        default_factory=dict,
        repr=False,
        description="Username to password, as written; the settings file is readable by its owner only",
    )

    @field_validator("realm")
    @classmethod
    def validate_realm(cls, value: str) -> str:
        """The realm is sent inside a quoted header value; a quote or control character would break out of it."""
        normalized = value.strip()
        if not normalized or any(character in '"\\' or ord(character) < 0x20 or ord(character) == 0x7F for character in normalized):
            raise ValueError("web.auth.http_basic.realm must be non-empty, without quotes, backslashes or control characters")
        return normalized

    @field_validator("accounts")
    @classmethod
    def validate_accounts(cls, value: dict[str, str]) -> dict[str, str]:
        """HTTP Basic splits the credential at the first colon, so a username cannot hold one."""
        for username, password in value.items():
            if not username or ":" in username:
                raise ValueError("web.auth.http_basic.accounts usernames must be non-empty and contain no ':'")
            if not password:
                raise ValueError(f"web.auth.http_basic.accounts {username!r} needs a non-empty password")
        return value


class AuthConfig(ConfigModel):
    """How a Web service recognizes who, or what, is making each request."""

    authenticators: list[str] | None = Field(
        default=None,
        description=(
            "Request authentication methods tried in order, first match wins: built-in names "
            "(session, jwt, api_key, http_basic, ip_allowlist) or import paths of project classes; ip_allowlist "
            "must come last. Unset: session when sessions are enabled, otherwise none"
        ),
    )
    login_backends: list[str] = Field(
        default_factory=lambda: ["users"],
        description=(
            "Credential checks tried in order at sign-in and when issuing tokens, first match "
            "wins: built-in names (users) or import paths of project classes"
        ),
    )
    unauthenticated_message: str = Field(
        default="Authentication required",
        description=(
            "Message of the 401 that authenticated_by and api_login_required give a program: one text for the whole "
            "service, never translated. The error code beside it, 1401, does not change"
        ),
    )
    jwt: JWTConfig = Field(default_factory=JWTConfig, description="Bearer access token settings")
    api_keys: dict[str, APIKeyConfig] = Field(
        default_factory=dict,
        description="Keys the api_key method accepts, by name; the name is request.ctx.auth.caller",
    )
    http_basic: HTTPBasicConfig = Field(default_factory=HTTPBasicConfig, description="Accounts the http_basic method accepts")
    ip_allowlist: dict[str, list[str]] = Field(
        default_factory=dict,
        description=(
            "Networks the ip_allowlist method accepts, by name; the name is request.ctx.auth.caller. The socket "
            "peer and the client address must both fall in one entry, so a proxy in front lists its own address too; "
            "list that proxy in web.trusted_proxies as well, or every visitor counts as the proxy and is admitted"
        ),
    )

    @field_validator("ip_allowlist")
    @classmethod
    def validate_ip_allowlist(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        """Each entry lists addresses or CIDR blocks; a block with host bits set is refused rather than widened."""
        for name, networks in value.items():
            if not networks:
                raise ValueError(f"web.auth.ip_allowlist {name!r} lists no networks")
            for network in networks:
                try:
                    ipaddress.ip_network(network)
                except ValueError as error:
                    raise ValueError(f"web.auth.ip_allowlist {name!r}: {error}") from None
        return value

    @model_validator(mode="after")
    def validate_distinct_api_keys(self) -> AuthConfig:
        """Two names on one key would leave it unclear which caller is calling."""
        seen: dict[str, str] = {}
        for name, key in self.api_keys.items():
            if key.secret in seen:
                raise ValueError(f"web.auth.api_keys {seen[key.secret]!r} and {name!r} share one secret")
            seen[key.secret] = name
        return self


class AccountConfig(ConfigModel):
    """Where the site's own account pages live; the built-in Admin keeps its pages under its own prefix."""

    login_url: str = Field(
        default="/login",
        description="Login page and its submit; requests that need a signed-in user are sent here",
    )
    logout_url: str = Field(default="/logout", description="Signs the browser out and returns it to the login page")
    login_redirect_url: str = Field(
        default="/",
        description="Where a sign-in lands without a safe 'next', and where a signed-in visitor of the login page goes",
    )
    password_reset_url: str | None = Field(
        default=None,
        description="The password reset request page; set, the login page links to it (install the reset flow there)",
    )
    profile_url: str = Field(
        default="/user-session",
        description="The signed-in user's own page; changing one's own password lives under it",
    )
    user_events_url: str = Field(
        default="/user-events",
        description="Server-sent events for the signed-in user (session ended, notifications); only with web.sse.enabled",
    )
    users_url: str = Field(default="/users", description="User management: the list, with each account's pages below it")
    roles_url: str = Field(default="/roles", description="Role management: the list, with each role's pages below it")

    @field_validator(
        "login_url", "logout_url", "login_redirect_url", "password_reset_url", "profile_url", "user_events_url", "users_url", "roles_url"
    )
    @classmethod
    def validate_paths(cls, value: str | None, info: ValidationInfo) -> str | None:
        """Registered as routes and redirected to, so plain local paths."""
        return None if value is None else _plain_site_path(value, f"web.account.{info.field_name}")


class MCPRateLimitConfig(ConfigModel):
    """How often one caller may call MCP tools: the MCP spec says servers MUST rate limit tool invocations."""

    enabled: bool = Field(default=True, description="Limit tools/call per caller (a signed-in user, an API key, or an anonymous address)")
    limit: int = Field(default=60, gt=0, description="Tool calls one caller may make per period")
    period: int = Field(default=60, gt=0, description="Length of the counting window in seconds")
    redis_alias: str | None = Field(
        default=None,
        min_length=1,
        description="Named Redis connection for the counters; unset uses web.session.redis_alias, as the login limit does",
    )


class MCPConfig(ConfigModel):
    """The MCP endpoint oldman.mcp.install_mcp() adds to this Web service: off until enabled here."""

    enabled: bool = Field(default=False, description="Turn on the MCP endpoint of a service whose init() calls install_mcp(app)")
    path: str = Field(default="/mcp", pattern=r"^/\S*$", description="Path of the MCP endpoint")
    allow_anonymous: bool = Field(
        default=False,
        description="Let requests with no credential call the tools that need no permission; browser credentials are refused either way",
    )
    callers: list[str] = Field(
        default_factory=list,
        description="Names in web.auth.api_keys that may use the endpoint; empty accepts no API key",
    )
    allowed_origins: list[str] = Field(
        default_factory=list,
        description="Origins a browser-based MCP client may call from; a request with any other Origin header gets 403",
    )
    max_request_body_size: int = Field(default=4 * 1024 * 1024, gt=0, description="Largest request body in bytes; larger gets 413")
    name: str | None = Field(default=None, description="Name the server reports to clients; unset uses core.site_name, then core.app_name")
    instructions: str | None = Field(default=None, description="Guidance a client may give the model about using these tools")
    rate_limit: MCPRateLimitConfig = Field(default_factory=MCPRateLimitConfig, description="Tool call rate limit")


class CORSConfig(ConfigModel):
    """Cross-origin (CORS) policy the server applies to every response: off while origins is empty.

    字段与服务器的 CORS 设置一一对应（``CORS_ORIGINS``、``CORS_ALLOW_CREDENTIALS``、``CORS_ALLOW_METHODS``、``CORS_ALLOW_HEADERS``、
    ``CORS_EXPOSE_HEADERS``、``CORS_MAX_AGE``），由 WebApplication 原样交给服务器。
    """

    origins: list[str] = Field(
        default_factory=list,
        description="Origins whose pages may read this site's responses: https://app.example.com, https://*.example.com "
        "for any subdomain, or * for any; empty turns CORS off",
    )
    allow_credentials: bool = Field(
        default=False,
        description="Let those pages send cookies and Authorization (Access-Control-Allow-Credentials); not together with origin *",
    )
    allow_methods: list[str] = Field(
        default_factory=lambda: ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"],
        description="Methods a preflight answer allows (Access-Control-Allow-Methods)",
    )
    allow_headers: list[str] | None = Field(
        default=None,
        description="Request headers a preflight answer allows; unset echoes the headers the preflight asks for",
    )
    expose_headers: list[str] = Field(default_factory=list, description="Response headers the page's script may read besides the simple ones")
    max_age: int = Field(default=600, ge=0, description="Seconds a browser may reuse a preflight answer; 0 sends none")

    @model_validator(mode="after")
    def validate_credentials_origins(self) -> CORSConfig:
        """Credentials for any origin would let every site read a signed-in user's responses."""
        if self.allow_credentials and "*" in self.origins:
            raise ValueError("web.cors.allow_credentials cannot be used with origins *; list the origins instead")
        return self


class NativeConfig(ConfigModel):
    """The native HTTP host of oldman-server: on Linux it serves whenever its extension is installed, unless turned off.

    字段与服务器的 ``NATIVE_SERVER``、``NATIVE_SHARDS``、``NATIVE_WORKER_CPUS``、``NATIVE_WORKER_LISTEN`` 一一对应，原样交给服务器，
    格式由服务器在启动时检查。
    """

    server: bool | None = Field(
        default=None,
        description="Unset: the native host serves on Linux when its extension is installed; true: it must (an error otherwise); "
        "false: the asyncio server",
    )
    shards: int | None = Field(default=None, description="Shards per serving process; unset: the server's choice, up to 3")
    worker_cpus: str | None = Field(
        default=None,
        description='CPU groups for the workers, such as "0,1,2;3,4,5"; the first CPU of each group runs Python. '
        "Unset: the server allots physical cores",
    )
    worker_listen: str | None = Field(
        default=None,
        description='Each worker\'s own address besides the shared one, {n} being its number: "/run/app/{n}.sock" or '
        '"127.0.0.1:81{n:02d}"; a proxy in front lists them all. Native host only',
    )


class WebConfig(ConfigModel):
    """Web server and browser-facing service config."""

    listen_host: str = Field(default="::", description="Web server listen host")
    listen_port: int = Field(default=17998, description="Web server listen port")
    listen_unix: str | None = Field(default=None, description="Unix socket path to listen on instead of listen_host and listen_port")
    unix_socket_mode: int = Field(
        default=0o666,
        description="Permissions of the unix sockets the server binds, in octal such as 0o660",
    )
    trusted_proxies: list[str] = Field(
        default_factory=list,
        description='Addresses or networks of the proxies in front (and "unix" for unix socket connections): only their '
        "connections' forwarded headers count, and X-Forwarded-For is read unless a header setting below says otherwise. "
        "Empty: a header setting counts for every connection; without one, only unix socket connections are trusted",
    )
    native: NativeConfig = Field(default_factory=NativeConfig, description="The native HTTP host of oldman-server")
    auto_reload: bool = Field(default=False, description="Enable source auto reload")
    workers: int = Field(default=1, description="Web server worker count")
    worker_health_timeout: float | None = Field(
        default=None,
        ge=1,
        description="Seconds a worker's event loop may go without a heartbeat before the worker manager restarts it; "
        "unset watches no worker. Applies with any number of workers: a Web service always runs under the worker manager",
    )
    access_log: bool = Field(default=False, description="Enable HTTP access logging")
    response_timeout: int = Field(default=120, description="Server response timeout in seconds")
    request_timeout: int = Field(default=120, description="Server request timeout in seconds")
    keep_alive_timeout: int = Field(default=120, description="Server keep-alive timeout in seconds")
    real_ip_header: str | None = Field(
        default=None,
        description="Header a proxy writes the client address into, such as X-Real-IP, instead of X-Forwarded-For; the proxy "
        "must overwrite what the client sent. Also list the proxy in trusted_proxies",
    )
    proxies_count: int | None = Field(
        default=None,
        description="Number of trusted proxies that append to X-Forwarded-For; unset: 1 with a trusted proxy and no other "
        "header setting, otherwise the header is ignored, as with 0",
    )
    forwarded_secret: OptionalSecret = Field(
        default=None,
        description="Secret a trusted proxy places in the RFC 7239 Forwarded header; unset ignores that header",
    )
    fallback_error_format: Literal["auto", "html", "json", "text"] = Field(
        default="auto",
        description="Server fallback error response format",
    )
    websocket_max_size: int = Field(default=2**20, description="Maximum WebSocket message size in bytes")
    websocket_ping_interval: int = Field(default=5, description="WebSocket ping interval in seconds")
    websocket_ping_timeout: int = Field(default=20, description="WebSocket ping timeout in seconds")
    domain: str = Field(default="http://localhost:17998", description="Public application domain")
    security: WebSecurityConfig = Field(
        default_factory=WebSecurityConfig,
        description="Web security settings",
    )
    session: SessionConfig = Field(default_factory=SessionConfig, description="Web session settings")
    auth: AuthConfig = Field(default_factory=AuthConfig, description="Request authentication settings")
    account: AccountConfig = Field(default_factory=AccountConfig, description="Addresses of the site's account pages")
    messages: MessagesConfig = Field(default_factory=MessagesConfig, description="One-time Web message settings")
    sse: SSEConfig = Field(default_factory=SSEConfig, description="Server-sent event settings")
    template: TemplateConfig = Field(default_factory=TemplateConfig, description="Template settings")
    static: StaticConfig = Field(default_factory=StaticConfig, description="Static asset settings")
    media: MediaConfig = Field(default_factory=MediaConfig, description="Media asset settings")
    frontend: FrontendConfig = Field(default_factory=FrontendConfig, description="Frontend build settings")
    mcp: MCPConfig = Field(default_factory=MCPConfig, description="MCP endpoint settings, used by oldman.mcp.install_mcp()")
    cors: CORSConfig = Field(default_factory=CORSConfig, description="Cross-origin (CORS) policy; off while origins is empty")

    @field_validator("unix_socket_mode", mode="before")
    @classmethod
    def parse_octal_mode(cls, value: Any) -> Any:
        """Read "0o660" or "660" as octal; a YAML integer such as 0o660 arrives already parsed.

        权限总是写成八进制：配置文件里出现十进制的 438 时，照着改成 660 会得到错误的权限，所以文本按八进制读。
        """
        mode = value
        if isinstance(value, str):
            try:
                mode = int(value, 8)
            except ValueError:
                raise ValueError(f"web.unix_socket_mode is an octal mode such as 0o660: {value!r}") from None
        # A socket needs no setuid, setgid or sticky bit, so anything above 0o777 is a decimal 660 or 644 meant as octal.
        if isinstance(mode, int) and not 0 <= mode <= 0o777:
            raise ValueError(f"web.unix_socket_mode is an octal mode from 0o000 to 0o777, written like 0o660: {value!r}")
        return mode

    @field_serializer("unix_socket_mode", when_used="json")
    def write_octal_mode(self, value: int) -> str:
        """Write the mode back in octal, so a synced settings file reads 0o666 rather than 438."""
        return f"0o{value:o}"


class DefaultSettings(YamlBaseSettings):
    """Complete runtime settings schema."""

    # Nested authentication validation must not print input mappings with credentials.
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    apps: tuple[str, ...] = Field(default=(), description="Installed App package paths")
    core: CoreConfig = Field(default_factory=CoreConfig, description="Core application settings")
    logging: LoggingConfig = Field(default_factory=LoggingConfig, description="Logging settings")
    process: ProcessConfig = Field(default_factory=ProcessConfig, description="Process lifecycle settings")
    web: WebConfig = Field(default_factory=WebConfig, description="Web server settings")
    i18n: I18nConfig = Field(default_factory=I18nConfig, description="Internationalization settings")
    database: DatabaseConfig = Field(default_factory=DatabaseConfig, description="Database settings")
    redis: RedisConfig = Field(default_factory=RedisConfig, description="Named Redis connection settings")
    nats: NATSConfig = Field(default_factory=NATSConfig, description="Named NATS connection settings")
    nats_bus: NATSBusConfig = Field(default_factory=NATSBusConfig, description="Core NATS event and RPC settings")
    taskiq: TaskiqConfig = Field(default_factory=TaskiqConfig, description="Distributed task settings")
    cache: RedisCacheConfig = Field(default_factory=RedisCacheConfig, description="Redis cache settings")
    http_client: HttpClientConfig = Field(default_factory=HttpClientConfig, description="HTTP client settings")
    storages: StoragesConfig = Field(default_factory=StoragesConfig, description="Named file storage settings")
    mail: MailConfig = Field(default_factory=MailConfig, description="Outgoing mail settings")
    proxy: ProxyConfig = Field(default_factory=ProxyConfig, description="Media proxy settings")

    @model_validator(mode="after")
    def validate_taskiq_connections(self) -> DefaultSettings:
        """Enabled task services must resolve both explicit connection aliases."""
        if self.taskiq.enabled:
            if self.taskiq.nats_alias not in self.nats:
                raise ValueError("taskiq.nats_alias does not identify a configured NATS connection")
            if self.taskiq.redis_alias not in self.redis:
                raise ValueError("taskiq.redis_alias does not identify a configured Redis connection")
        return self

    @model_validator(mode="after")
    def validate_cache_connection(self) -> DefaultSettings:
        """Resolve the cache alias up front instead of at the first cache call.

        The cache reads `cache.client` lazily, in four different places, so a misspelled
        alias used to survive startup and surface much later as a connection error from
        whichever feature happened to touch the cache first. Session and SSE aliases are
        already checked before the service runs; this puts the cache on the same footing.
        """
        if self.cache.client not in self.redis:
            raise ValueError("cache.client does not identify a configured Redis connection")
        return self

    @model_validator(mode="after")
    def validate_nats_bus_connection(self) -> DefaultSettings:
        """Resolve the enabled bus alias without reading credentials or connecting."""
        if self.nats_bus.enabled and self.nats_bus.nats_alias not in self.nats:
            raise ValueError("nats_bus.nats_alias does not identify a configured NATS connection")
        return self

    @model_validator(mode="before")
    @classmethod
    def validate_explicit_default_storage(cls, value: Any) -> Any:
        """Require an explicit default backend whenever storages is declared."""
        if isinstance(value, Mapping) and "storages" in value:
            configured = value["storages"]
            if not isinstance(configured, Mapping) or "default" not in configured:
                raise ValueError("explicit storages settings must define 'default'")
        return value


__all__ = [
    "CoreConfig",
    "LoggingConfig",
    "ProcessConfig",
    "CSRFConfig",
    "FingerprintRateLimitConfig",
    "FingerprintSecurityConfig",
    "WebSecurityConfig",
    "SessionConfig",
    "SSEConfig",
    "TemplateConfig",
    "StaticConfig",
    "I18nLanguageConfig",
    "I18nConfig",
    "DatabaseConfig",
    "RedisConnectionConfig",
    "RedisConfig",
    "RedisCacheConfig",
    "NATSConnectionConfig",
    "NATSConfig",
    "NATSBusConfig",
    "TaskiqConfig",
    "HttpClientConfig",
    "StorageBackendConfig",
    "StoragesConfig",
    "MediaConfig",
    "ProxyConfig",
    "SMTPMailConfig",
    "MailConfig",
    "FrontendConfig",
    "MessagesConfig",
    "JWTConfig",
    "APIKeyConfig",
    "HTTPBasicConfig",
    "AuthConfig",
    "AccountConfig",
    "MCPRateLimitConfig",
    "MCPConfig",
    "WebConfig",
    "DefaultSettings",
]
