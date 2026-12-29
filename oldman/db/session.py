"""Database engine and async session lifecycle management."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Any, TypeVar, overload

from sqlalchemy import AsyncAdaptedQueuePool, event, util
from sqlalchemy.engine import URL, CursorResult, Result, ScalarResult, make_url
from sqlalchemy.exc import NoSuchModuleError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_scoped_session,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.ext.asyncio import AsyncSession as SQLAlchemyAsyncSession
from sqlalchemy.pool import Pool
from sqlalchemy.sql import Executable, Select
from sqlalchemy.sql.dml import UpdateBase

from oldman.conf.schemas import DatabaseConfig
from oldman.db.models import MANAGED_INFO_KEY, Base
from oldman.logging import logger
from oldman.storage.lifecycle import WriteSession, finalize_model_files, take_file_cleanup_records

_T = TypeVar("_T")


class AsyncSession(SQLAlchemyAsyncSession):
    """The session DatabaseManager hands out: SQLAlchemy's AsyncSession plus ``exec()``.

    ``exec()`` runs the statement like ``execute()``; a ``select()`` of exactly one model or one column comes back as
    those values (``.all()`` is a list of models or of the column's values, ``.one()`` one of them), anything else
    as ``execute()`` returns it. Use ``execute()`` when you want rows even from a one-column select.
    """

    @overload
    async def exec(
        self,
        statement: Select[tuple[_T]],
        *,
        params: Mapping[str, Any] | None = None,
        execution_options: Mapping[str, Any] = util.EMPTY_DICT,
        bind_arguments: dict[str, Any] | None = None,
    ) -> ScalarResult[_T]: ...

    @overload
    async def exec(
        self,
        statement: UpdateBase,
        *,
        params: Mapping[str, Any] | None = None,
        execution_options: Mapping[str, Any] = util.EMPTY_DICT,
        bind_arguments: dict[str, Any] | None = None,
    ) -> CursorResult[Any]: ...

    @overload
    async def exec(
        self,
        statement: Executable,
        *,
        params: Mapping[str, Any] | None = None,
        execution_options: Mapping[str, Any] = util.EMPTY_DICT,
        bind_arguments: dict[str, Any] | None = None,
    ) -> Result[Any]: ...

    async def exec(
        self,
        statement: Executable,
        *,
        params: Mapping[str, Any] | None = None,
        execution_options: Mapping[str, Any] = util.EMPTY_DICT,
        bind_arguments: dict[str, Any] | None = None,
    ) -> ScalarResult[Any] | Result[Any]:
        result = await self.execute(statement, params, execution_options=execution_options, bind_arguments=bind_arguments)
        if isinstance(statement, Select) and len(statement.column_descriptions) == 1:
            return result.scalars()
        return result


DatabaseConfigSource = DatabaseConfig | Callable[[], DatabaseConfig]
DebugSource = bool | Callable[[], bool]


class DatabaseNotConfiguredError(RuntimeError):
    """Report database use before a valid database URL is available."""


SERVER_POOL_DEFAULTS: dict[str, Any] = {
    "pool_size": 100,
    "poolclass": AsyncAdaptedQueuePool,
    "max_overflow": 10,
    "pool_timeout": 30,
    "pool_recycle": 1800,
}

DATABASE_DRIVER_PACKAGES = {
    "aiosqlite": "aiosqlite",
    "aiomysql": "aiomysql",
    "asyncpg": "asyncpg",
    "psycopg": "psycopg",
}


def _enable_sqlite_foreign_keys(
    engine: AsyncEngine,
    database_url: URL | str,
) -> None:
    """Enable foreign-key enforcement on every new SQLite connection."""
    if make_url(database_url).get_backend_name() != "sqlite":
        return

    @event.listens_for(engine.sync_engine, "connect")
    def set_sqlite_pragma(
        dbapi_connection: Any,
        _connection_record: Any,
    ) -> None:
        """Apply SQLite's connection-local foreign-key setting once."""
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()


class DatabaseManager:
    """Own one lazily initialized async engine and its session factories."""

    def __init__(
        self,
        config: DatabaseConfigSource,
        *,
        debug: DebugSource = False,
        pool_size: int | None = None,
        pool_class: type[Pool] | None = None,
        max_overflow: int | None = None,
        pool_timeout: float | None = None,
        pool_recycle: int | None = None,
        enable_sql_logging: bool | None = None,
        cache_pool_size: int | None = None,
        cache_pool_timeout: float | None = None,
    ) -> None:
        if not isinstance(config, DatabaseConfig) and not callable(config):
            raise TypeError("DatabaseManager requires DatabaseConfig or a DatabaseConfig factory")
        if not isinstance(debug, bool) and not callable(debug):
            raise TypeError("debug must be a bool or a bool factory")
        # As database.cache_pool_size / cache_pool_timeout in settings: QueuePool takes 0 as "no limit".
        for name, value in (("cache_pool_size", cache_pool_size), ("cache_pool_timeout", cache_pool_timeout)):
            if value is not None and value <= 0:
                raise ValueError(f"{name} must be greater than 0")

        self._config_source = config
        self._resolved_config = config if isinstance(config, DatabaseConfig) else None
        self._debug_source = debug
        self._pool_size = pool_size
        self._pool_class = pool_class
        self._max_overflow = max_overflow
        self._pool_timeout = pool_timeout
        self._pool_recycle = pool_recycle
        self._enable_sql_logging = enable_sql_logging
        self._cache_pool_size = cache_pool_size
        self._cache_pool_timeout = cache_pool_timeout

        self._engine: AsyncEngine | None = None
        self._cache_engine: AsyncEngine | None = None
        self._cache_session_maker: async_sessionmaker[AsyncSession] | None = None
        self.async_session: async_sessionmaker[AsyncSession] | None = None
        self.async_scoped_session: async_scoped_session[AsyncSession] | None = None
        self.read_session_maker: async_sessionmaker[AsyncSession] | None = None
        self._tracker: Any | None = None
        self._initialize_lock = asyncio.Lock()

    @property
    def is_initialized(self) -> bool:
        """Return whether this process has published an engine."""
        return self._engine is not None

    @property
    def engine(self) -> AsyncEngine:
        """Return the initialized engine without performing hidden sync setup."""
        if self._engine is None:
            raise DatabaseNotConfiguredError("DatabaseManager is not initialized; await initialize() or use a session context")
        return self._engine

    def _config(self) -> DatabaseConfig:
        """Resolve and retain this manager's fixed database configuration."""
        if self._resolved_config is not None:
            return self._resolved_config

        source = self._config_source
        if not callable(source):
            raise TypeError("DatabaseManager requires DatabaseConfig or a DatabaseConfig factory")
        resolved = source()
        if not isinstance(resolved, DatabaseConfig):
            raise TypeError("Database configuration factory must return DatabaseConfig")
        self._resolved_config = resolved
        return resolved

    def _debug(self) -> bool:
        """Resolve the engine echo fallback without importing project settings."""
        source = self._debug_source
        resolved = source() if callable(source) else source
        if not isinstance(resolved, bool):
            raise TypeError("Database debug factory must return bool")
        return resolved

    def _engine_options(
        self,
        config: DatabaseConfig,
        database_url: URL,
    ) -> dict[str, Any]:
        """Build SQLAlchemy options while preserving server pool defaults."""
        resolved_echo = config.echo if config.echo is not None else self._debug()
        options: dict[str, Any] = {"echo": resolved_echo}
        if database_url.get_backend_name() != "sqlite":
            options.update(SERVER_POOL_DEFAULTS)

        # Explicit constructor values override server defaults and remain available
        # for advanced SQLite pool choices.
        overrides = {
            "pool_size": self._pool_size,
            "poolclass": self._pool_class,
            "max_overflow": self._max_overflow,
            "pool_timeout": self._pool_timeout,
            "pool_recycle": self._pool_recycle,
        }
        options.update({name: value for name, value in overrides.items() if value is not None})
        return options

    async def initialize(self) -> None:
        """Create and atomically publish this manager's engine on first use."""
        if self._engine is not None:
            return

        async with self._initialize_lock:
            if self._engine is not None:
                return

            config = self._config()
            if not config.url:
                raise DatabaseNotConfiguredError("settings.database.url is required before opening database sessions")

            database_url = make_url(config.url)
            _, separator, driver_name = database_url.drivername.partition("+")
            engine_options = self._engine_options(config, database_url)
            try:
                candidate_engine = create_async_engine(
                    config.url,
                    **engine_options,
                )
            except (ModuleNotFoundError, NoSuchModuleError) as exc:
                resolved_driver = driver_name if separator else getattr(exc, "name", None) or database_url.drivername
                package = DATABASE_DRIVER_PACKAGES.get(
                    resolved_driver,
                    resolved_driver,
                )
                raise RuntimeError(
                    f"Database driver {resolved_driver!r} is not installed; add the {package!r} package to the project dependencies"
                ) from exc

            try:
                _enable_sqlite_foreign_keys(candidate_engine, database_url)
                candidate_session = async_sessionmaker(
                    candidate_engine,
                    class_=AsyncSession,
                    sync_session_class=WriteSession,
                    expire_on_commit=False,
                )
                candidate_scoped_session = async_scoped_session(
                    candidate_session,
                    scopefunc=asyncio.current_task,
                )
                candidate_read_session = async_sessionmaker(
                    candidate_engine,
                    class_=AsyncSession,
                    expire_on_commit=False,
                    autoflush=False,
                )
                tracking_enabled = config.enable_sql_logging if self._enable_sql_logging is None else self._enable_sql_logging
                candidate_tracker = None
                if tracking_enabled:
                    from oldman.db.sqlalchemy.log import SQLQueryTracker

                    candidate_tracker = SQLQueryTracker()
                    candidate_tracker.setup_logging(candidate_engine.sync_engine)
            except BaseException as exc:
                try:
                    await candidate_engine.dispose()
                except BaseException as cleanup_error:
                    exc.add_note(f"Database candidate engine cleanup also failed: {cleanup_error}")
                raise

            # Publish only after every object has been created successfully.
            self._engine = candidate_engine
            self.async_session = candidate_session
            self.async_scoped_session = candidate_scoped_session
            self.read_session_maker = candidate_read_session
            self._tracker = candidate_tracker
            logger.info(
                "Configured database engine: %s",
                database_url.render_as_string(hide_password=True),
            )

    async def close(self) -> None:
        """Dispose this manager's engines and allow later lazy reinitialization."""
        async with self._initialize_lock:
            if self._cache_engine is not None:
                await self._cache_engine.dispose()
            self._cache_engine = None
            self._cache_session_maker = None
            if self._engine is not None:
                await self._engine.dispose()
            self._engine = None
            self.async_session = None
            self.async_scoped_session = None
            self.read_session_maker = None
            self._tracker = None

    def _get_async_session(self, scoped: bool = False) -> AsyncSession:
        """Create a regular or current-task-scoped session."""
        if scoped:
            if self.async_scoped_session is None:
                raise DatabaseNotConfiguredError("DatabaseManager is not initialized")
            return self.async_scoped_session()
        if self.async_session is None:
            raise DatabaseNotConfiguredError("DatabaseManager is not initialized")
        return self.async_session()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncSession]:
        """Yield a new session inside a transaction that commits on success and rolls back on error.

        There is no savepoint form: on a new session it opened an outer transaction nobody
        committed, and closing the session rolled the writes back. A savepoint belongs on the
        session that holds the transaction - ``session.begin_nested()``.
        """
        async with self._write_session() as session:
            yield session

    @asynccontextmanager
    async def get_session(
        self,
        request_info: str = "",
    ) -> AsyncIterator[AsyncSession]:
        """Yield a write session and optionally summarize its tracked queries."""
        await self.initialize()
        if self._tracker is None:
            async with self._write_session() as session:
                yield session
            return

        async with self._tracker.track() as tracker_data:
            try:
                async with self._write_session() as session:
                    yield session
            finally:
                queries = tracker_data["queries"]
                if queries:
                    self._tracker.check_performance(queries, request_info)
                    self._tracker.log_summary(queries, request_info)

    @asynccontextmanager
    async def _write_session(self) -> AsyncIterator[AsyncSession]:
        """Yield a new session inside a transaction, then close it and delete the files its rows no longer name.

        请求可能在收尾途中被取消（访客断线）：SQLAlchemy 的 ``begin()`` 保证提交、关闭都做完才往外抛，逐个 ``await`` 会停在半路。
        """
        await self.initialize()
        if self.async_session is None:
            raise DatabaseNotConfiguredError("DatabaseManager is not initialized")
        session: AsyncSession | None = None
        try:
            async with self.async_session.begin() as session:
                yield session
        finally:
            if session is not None:
                await session.close()  # ``begin()`` leaves it open when the commit itself fails
                records = take_file_cleanup_records(session)
                if records:
                    await finalize_model_files(self, records)

    @asynccontextmanager
    async def get_read_session(self) -> AsyncIterator[AsyncSession]:
        """Yield an autoflush-disabled session without an explicit transaction."""
        await self.initialize()
        if self.read_session_maker is None:
            raise DatabaseNotConfiguredError("DatabaseManager is not initialized")
        async with self.read_session_maker() as session:  # closed in full even if the request is cancelled meanwhile
            yield session

    async def _cache_sessions(self) -> async_sessionmaker[AsyncSession]:
        """Create the model cache's engine on first use: same database, its own small pool.

        A request already holds a connection from the main pool; taking a second one from
        that same pool to fill the cache would, under load, leave every request waiting for
        a connection another request holds. A separate pool keeps the two from ever waiting
        on each other.
        """
        await self.initialize()
        if self._cache_session_maker is not None:
            return self._cache_session_maker
        async with self._initialize_lock:
            if self._cache_session_maker is not None:
                return self._cache_session_maker
            config = self._config()
            assert config.url is not None  # initialize() refused a missing URL
            database_url = make_url(config.url)
            if database_url.get_backend_name() == "sqlite" and (
                database_url.database in (None, "", ":memory:") or database_url.query.get("mode") == "memory"
            ):
                raise ValueError("the model cache reads through a second connection, and an in-memory SQLite database is empty to any other")
            options = self._engine_options(config, database_url)
            options.update(
                poolclass=AsyncAdaptedQueuePool,
                pool_size=config.cache_pool_size if self._cache_pool_size is None else self._cache_pool_size,
                max_overflow=0,
                pool_timeout=config.cache_pool_timeout if self._cache_pool_timeout is None else self._cache_pool_timeout,
            )
            engine = create_async_engine(config.url, **options)
            self._cache_engine = engine
            self._cache_session_maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)
            return self._cache_session_maker

    @asynccontextmanager
    async def cache_fill_session(self) -> AsyncIterator[AsyncSession]:
        """Yield a session for the model cache's fill queries; not for application code.

        Every fill runs in a fresh, short transaction on the cache pool, so what it stores
        was committed before the fill began and never includes a caller's uncommitted work.
        """
        async with (await self._cache_sessions())() as session:
            yield session

    async def create_db_and_tables(self) -> None:
        """Create managed metadata for low-level tests, never for deployment."""
        await self.initialize()
        managed_tables = [table for table in Base.metadata.sorted_tables if table.info.get(MANAGED_INFO_KEY, True)]
        async with self.engine.begin() as connection:
            await connection.run_sync(
                lambda sync_connection: Base.metadata.create_all(
                    sync_connection,
                    tables=managed_tables,
                )
            )


def _configured_database() -> DatabaseConfig:
    """Resolve the concrete project database only when the default manager is used."""
    from oldman.conf import settings

    return settings.database


def _configured_debug() -> bool:
    """Resolve the project debug flag for default engine echo behavior."""
    from oldman.conf import settings

    return settings.core.debug


db_manager = DatabaseManager(_configured_database, debug=_configured_debug)

__all__ = [
    "DATABASE_DRIVER_PACKAGES",
    "SERVER_POOL_DEFAULTS",
    "AsyncSession",
    "DatabaseConfigSource",
    "DatabaseManager",
    "DatabaseNotConfiguredError",
    "db_manager",
]
