"""Compare columns and checks the way the connected database stores them, not the way they were written.

数据库读回来的写法常和模型里的不同：SQLite 把 ``now()`` 存成 ``CURRENT_TIMESTAMP``；MySQL 没有布尔类型，``true`` 读回来是 ``'1'``，
``(CURRENT_TIMESTAMP)`` 读回来是 ``now()``，CHECK 还会加上反引号和括号。生成迁移、判断改名、接管已有表都用这里的同一套比较，
否则同一列在一处算相同、在另一处算不同。
"""

from __future__ import annotations

import re
from typing import Any

from alembic.migration import MigrationContext
from sqlalchemy import Boolean, Column, DefaultClause
from sqlalchemy.engine import Dialect

_MYSQL_DIALECTS = frozenset({"mysql", "mariadb"})
_CURRENT_TIME = re.compile(r"(?:now|current_timestamp|localtime|localtimestamp)(?:\((\d*)\))?")
_BOOLEAN_DEFAULTS = {"1": "1", "true": "1", "0": "0", "false": "0"}


def is_mysql(dialect: Dialect) -> bool:
    """Whether the connected database is MySQL or MariaDB."""
    return dialect.name in _MYSQL_DIALECTS


def compare_server_default(
    context: MigrationContext,
    inspected_column: Column[Any],
    metadata_column: Column[Any],
    inspected_default: str | None,
    metadata_default: object,
    rendered_metadata_default: str | None,
) -> bool | None:
    """Alembic's ``compare_server_default`` hook: settle what its MySQL comparison reports as changed.

    返回 False 表示相同，True 表示不同，None 交回 Alembic 自己比较。只处理两种 MySQL 写法：「当前时间」的几个同义名，以及布尔列的
    ``true``/``false`` 与 ``1``/``0``。
    """
    del inspected_column, metadata_default
    if not is_mysql(context.dialect) or inspected_default is None or rendered_metadata_default is None:
        return None
    inspected = _bare_default(inspected_default)
    declared = _bare_default(rendered_metadata_default)
    if isinstance(metadata_column.type, Boolean):
        inspected_value = _BOOLEAN_DEFAULTS.get(inspected.strip("'"))
        declared_value = _BOOLEAN_DEFAULTS.get(declared.strip("'"))
        return None if inspected_value is None or declared_value is None else inspected_value != declared_value
    inspected_time = _CURRENT_TIME.fullmatch(inspected)
    declared_time = _CURRENT_TIME.fullmatch(declared)
    if inspected_time is not None and declared_time is not None:
        # now() and now(6) differ in fractional digits; an omitted precision is 0.
        return int(inspected_time[1] or 0) != int(declared_time[1] or 0)
    return None


def column_type_changed(context: MigrationContext, reflected: Column[Any], declared: Column[Any]) -> bool:
    """Whether makemigrations would report a different type for this column."""
    dialect = context.dialect
    if str(reflected.type.compile(dialect=dialect)).casefold() == str(declared.type.compile(dialect=dialect)).casefold():
        return False
    return bool(context.impl.compare_type(reflected, declared))


def column_default_changed(context: MigrationContext, reflected: Column[Any], declared: Column[Any]) -> bool:
    """Whether makemigrations would report a different server default for this column."""
    old, new = reflected.server_default, declared.server_default
    if old is None and new is None:
        return False
    if not isinstance(old, DefaultClause | None) or not isinstance(new, DefaultClause | None):
        # Computed and identity columns have no default expression to compare.
        return True
    old_text = _default_text(old, context.dialect)
    new_text = _default_text(new, context.dialect)
    changed = compare_server_default(context, reflected, declared, old_text, new, new_text)
    if changed is None:
        changed = context.impl.compare_server_default(reflected, declared, new_text, old_text)
    return bool(changed)


def normalized_check(expression: object, dialect: Dialect) -> str:
    """One check expression without the formatting the database adds to it.

    MySQL 给每一层都加括号、给列名加反引号、给字符串加字符集前缀，所以在 MySQL 上去掉这些再比较。代价是只有括号位置不同的两个
    表达式会被当成相同；MySQL 改写得更多的表达式（例如把 ``NOT (a > 3)`` 存成 ``a <= 3``）仍算不同。
    """
    text = re.sub(r"\s+", " ", str(expression).strip()).casefold()
    if not is_mysql(dialect):
        return text
    text = re.sub(r"\b_utf8mb[34](?=')", "", text).replace("!=", "<>")
    return re.sub(r"[`()\s]", "", text)


def _default_text(default: DefaultClause | None, dialect: Dialect) -> str | None:
    """Render one server default as SQL text for this database."""
    if default is None:
        return None
    if isinstance(default.arg, str):
        return default.arg
    return str(default.arg.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))


def _bare_default(default: str) -> str:
    """Drop the parentheses MySQL keeps around an expression default and fold its case."""
    text = default.strip().casefold()
    return text[1:-1].strip() if text.startswith("(") and text.endswith(")") else text


__all__ = ["column_default_changed", "column_type_changed", "compare_server_default", "is_mysql", "normalized_check"]
