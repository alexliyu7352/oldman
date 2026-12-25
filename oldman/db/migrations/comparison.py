"""Compare columns and checks the way the connected database stores them, not the way they were written.

MySQL 读回来的写法和模型里的常常不同：没有布尔类型，``true`` 读回来是 ``'1'``，``server_default="0"`` 的小数列读回来是 ``'0.00'``，
``NOT (a > 3)`` 读回来是 ``a <= 3``。这些改写列不完，所以不在这里猜：把模型的定义交给 MySQL 建成临时表，读回来再比较。
生成迁移、判断改名、接管已有表都用这里的同一套比较。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from alembic.migration import MigrationContext
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    ColumnElement,
    Connection,
    DefaultClause,
    Enum,
    Integer,
    MetaData,
    Table,
    column,
    inspect,
    text,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.sql import visitors
from sqlalchemy.types import TypeEngine

_MYSQL_DIALECTS = frozenset({"mysql", "mariadb"})
_CURRENT_TIME = re.compile(r"\(?(?:now|current_timestamp|localtime|localtimestamp)(?:\((\d*)\))?\)?", re.IGNORECASE)
_PROBE_TABLE = "oldman_stored_form"
_PROBE_KEY = "oldman_stored_form_id"


def is_mysql(dialect: Dialect) -> bool:
    """Whether the connected database is MySQL or MariaDB."""
    return dialect.name in _MYSQL_DIALECTS


@dataclass(frozen=True)
class StoredForm:
    """A model table's columns and checks as the connected database reports them once stored."""

    columns: Mapping[str, Column[Any]]
    checks: Mapping[CheckConstraint, str]


def stored_form(connection: Connection, declared: Table, *, existing: str) -> StoredForm:
    """How the database would store a model's columns and checks next to the table named ``existing``.

    MySQL 上建一张临时表再读回来：只有当前连接看得到，不会提交当前事务，用完就删；账号要有 CREATE TEMPORARY TABLES 权限。
    字符集跟 ``existing`` 一致，否则同一个类型会因为表的默认字符集不同而写法不同。其他数据库直接用模型自己的定义。
    """
    checks = [constraint for constraint in declared.constraints if isinstance(constraint, CheckConstraint)]
    if not is_mysql(connection.dialect):
        return StoredForm({str(item.name): item for item in declared.columns}, {check: normalized_check(check.sqltext) for check in checks})
    options = {name: value for name, value in inspect(connection).get_table_options(existing).items() if name.endswith(("charset", "collate"))}
    probe = Table(
        _PROBE_TABLE,
        MetaData(),
        # Some servers refuse a table without a primary key (sql_require_primary_key).
        Column(_PROBE_KEY, Integer, primary_key=True, autoincrement=False),
        *(Column(item.name, _plain_type(item), nullable=item.nullable, server_default=_plain_default(item)) for item in declared.columns),
        # MySQL keeps check names unique in a database, so the model's own names are taken.
        *(CheckConstraint(_detached(check.sqltext), name=f"{_PROBE_TABLE}_{index}") for index, check in enumerate(checks)),
        prefixes=["TEMPORARY"],
        **options,
    )
    probe.create(connection, checkfirst=False)
    try:
        inspector = inspect(connection)
        columns = Table(_PROBE_TABLE, MetaData(), autoload_with=connection).columns
        texts = {check["name"]: normalized_check(check["sqltext"]) for check in inspector.get_check_constraints(_PROBE_TABLE)}
    finally:
        connection.execute(text(f"DROP TEMPORARY TABLE {_PROBE_TABLE}"))
    return StoredForm(
        {name: item for name, item in columns.items() if name != _PROBE_KEY},
        {check: texts[f"{_PROBE_TABLE}_{index}"] for index, check in enumerate(checks)},
    )


def column_type_changed(reflected: Column[Any], stored: Column[Any], dialect: Dialect) -> bool:
    """Whether two columns have different types; ``stored`` comes from ``stored_form``."""
    return str(reflected.type.compile(dialect=dialect)).casefold() != str(stored.type.compile(dialect=dialect)).casefold()


def column_default_changed(context: MigrationContext, reflected: Column[Any], stored: Column[Any]) -> bool:
    """Whether two columns have different server defaults; ``stored`` comes from ``stored_form``."""
    old, new = reflected.server_default, stored.server_default
    if old is None and new is None:
        return False
    if not isinstance(old, DefaultClause | None) or not isinstance(new, DefaultClause | None):
        # Computed and identity columns have no default expression to compare.
        return True
    if is_mysql(context.dialect):
        return stored_defaults_differ(old, new)
    return bool(context.impl.compare_server_default(reflected, stored, _default_text(new, context.dialect), _default_text(old, context.dialect)))


def normalized_check(expression: object) -> str:
    """One check expression without differences in case, spacing and MySQL's character set prefix."""
    folded = re.sub(r"\s+", " ", str(expression).strip()).casefold()
    return re.sub(r"\b_[a-z0-9]+(?=')", "", folded)


def stored_defaults_differ(first: object, second: object) -> bool:
    """Compare two server defaults read back from MySQL.

    MySQL 把 ``CURRENT_TIMESTAMP`` 和 ``(now())`` 分开存，意思却一样，所以「当前时间」的几个名字要当成相同，只比较小数位数。
    """
    texts = [str(default.arg) if isinstance(default, DefaultClause) else None for default in (first, second)]
    times = [_CURRENT_TIME.fullmatch(item) if item is not None else None for item in texts]
    if times[0] is not None and times[1] is not None:
        return int(times[0][1] or 0) != int(times[1][1] or 0)
    return texts[0] != texts[1]


def _detached(expression: ColumnElement[Any]) -> ColumnElement[Any]:
    """A check expression whose columns no longer belong to the model's table, so using it does not touch the model."""

    def without_table(element: Any, **kw: Any) -> Any:
        del kw
        return column(element.name, element.type) if isinstance(element, Column) else None

    return visitors.replacement_traverse(expression, {}, without_table)


def _plain_type(source: Column[Any]) -> TypeEngine[Any]:
    """The type of one probe column, without the check that Boolean and Enum can add on their own."""
    type_ = source.type.copy()
    if isinstance(type_, Boolean | Enum):
        type_.create_constraint = False
    return type_


def _plain_default(source: Column[Any]) -> Any:
    """The default to store with a probe column; a computed column has none."""
    return source.server_default.arg if isinstance(source.server_default, DefaultClause) else None


def _default_text(default: DefaultClause | None, dialect: Dialect) -> str | None:
    """Render one server default as SQL text for this database."""
    if default is None:
        return None
    if isinstance(default.arg, str):
        return default.arg
    return str(default.arg.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))


__all__ = [
    "StoredForm",
    "column_default_changed",
    "column_type_changed",
    "is_mysql",
    "normalized_check",
    "stored_defaults_differ",
    "stored_form",
]
