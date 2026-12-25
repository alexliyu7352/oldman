"""How migrations compare what a database reports with a model, and which imports a revision needs."""

from __future__ import annotations

import unittest
from typing import Any

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import ops
from sqlalchemy.dialects import mysql, postgresql, sqlite

from oldman.db.migrations.comparison import compare_server_default, normalized_check
from oldman.db.migrations.revisions import _render_operations


class ServerDefaultComparisonTests(unittest.TestCase):
    """The answers on MySQL; None leaves the comparison to Alembic."""

    def compare(self, type_: sa.types.TypeEngine[Any], inspected: str | None, declared: str | None, dialect: str = "mysql") -> bool | None:
        context = MigrationContext.configure(dialect_name=dialect)
        column = sa.Column("value", type_)
        return compare_server_default(context, column, column, inspected, None, declared)

    def test_the_names_of_the_current_time_are_one_default(self) -> None:
        for inspected, declared in (("(now())", "now()"), ("CURRENT_TIMESTAMP", "(CURRENT_TIMESTAMP)"), ("CURRENT_TIMESTAMP(6)", "now(6)")):
            self.assertIs(False, self.compare(sa.DateTime(), inspected, declared), (inspected, declared))
        self.assertIs(True, self.compare(sa.DateTime(), "CURRENT_TIMESTAMP(6)", "now()"))

    def test_boolean_words_and_digits_are_one_default(self) -> None:
        self.assertIs(False, self.compare(sa.Boolean(), "'1'", "true"))
        self.assertIs(False, self.compare(sa.Boolean(), "'0'", "0"))
        self.assertIs(True, self.compare(sa.Boolean(), "'1'", "false"))

    def test_other_defaults_are_left_to_alembic(self) -> None:
        self.assertIsNone(self.compare(sa.String(20), "'now()'", "now()"))
        self.assertIsNone(self.compare(sa.Integer(), "'1'", "true"))
        self.assertIsNone(self.compare(sa.DateTime(), None, "now()"))
        self.assertIsNone(self.compare(sa.DateTime(), "CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP", "now()"))
        self.assertIsNone(self.compare(sa.Boolean(), "'1'", "false", dialect="sqlite"))

    def test_checks_lose_the_formatting_only_mysql_adds(self) -> None:
        stored = "((`kind` in (_utf8mb4'x',_utf8mb4'y')) and (`a` <> `b`))"
        self.assertEqual(normalized_check("kind IN ('x', 'y') AND a != b", mysql.dialect()), normalized_check(stored, mysql.dialect()))
        self.assertNotEqual(normalized_check("(a >= 0)", sqlite.dialect()), normalized_check("a >= 0", sqlite.dialect()))


class RevisionImportTests(unittest.TestCase):
    """A type rendered through its dialect module needs that module's import line."""

    def imports(self, dialect: str, type_: sa.types.TypeEngine[Any]) -> tuple[str, set[str]]:
        table = sa.Table("shop", sa.MetaData(), sa.Column("value", type_))
        return _render_operations(ops.UpgradeOps(ops=[ops.CreateTableOp.from_table(table)]), MigrationContext.configure(dialect_name=dialect))

    def test_dialect_types_bring_their_import(self) -> None:
        source, imports = self.imports("postgresql", postgresql.JSONB())
        self.assertIn("postgresql.JSONB(", source)
        self.assertEqual({"from sqlalchemy.dialects import postgresql"}, imports)

    def test_generic_types_need_no_import(self) -> None:
        self.assertEqual(set(), self.imports("sqlite", sa.String(20))[1])


if __name__ == "__main__":
    unittest.main()
