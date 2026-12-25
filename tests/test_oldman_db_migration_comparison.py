"""How migrations compare what a database reports with a model, and which imports a revision needs."""

from __future__ import annotations

import unittest
from typing import Any

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import ops
from sqlalchemy.dialects import postgresql, sqlite

from oldman.db.migrations.comparison import column_type_changed, normalized_check, stored_defaults_differ
from oldman.db.migrations.revisions import _render_operations


class StoredFormTests(unittest.TestCase):
    """What can be settled without asking a MySQL server; the rest is in test_oldman_db_migration_mysql."""

    def test_the_names_of_the_current_time_are_one_default(self) -> None:
        def differ(first: str, second: str) -> bool:
            return stored_defaults_differ(sa.DefaultClause(sa.text(first)), sa.DefaultClause(sa.text(second)))

        for first, second in (("(now())", "CURRENT_TIMESTAMP"), ("CURRENT_TIMESTAMP", "(localtime())"), ("CURRENT_TIMESTAMP(6)", "(now(6))")):
            self.assertFalse(differ(first, second), (first, second))
        self.assertTrue(differ("CURRENT_TIMESTAMP(6)", "(now())"))
        self.assertTrue(differ("'now()'", "(now())"))
        self.assertTrue(differ("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP", "CURRENT_TIMESTAMP"))
        self.assertTrue(stored_defaults_differ(sa.DefaultClause("0"), None))

    def test_checks_differ_by_more_than_spacing_and_case(self) -> None:
        self.assertEqual(normalized_check("(`kind` = _utf8mb4'x')"), normalized_check("(`KIND`  = 'x')"))
        self.assertNotEqual(normalized_check("a > 0 AND (b > 0 OR c > 0)"), normalized_check("(a > 0 AND b > 0) OR c > 0"))

    def test_a_type_that_only_lost_its_arguments_is_changed(self) -> None:
        """Alembic's own comparison calls these equal, and a renamed column would keep the old type unnoticed."""
        for dialect, old, new in (
            (postgresql.dialect(), sa.Numeric(10, 2), sa.Numeric()),
            (postgresql.dialect(), sa.Integer(), postgresql.ARRAY(sa.Integer())),
            (sqlite.dialect(), sa.String(50), sa.String()),
        ):
            self.assertTrue(column_type_changed(sa.Column("value", old), sa.Column("value", new), dialect), (old, new))
        self.assertFalse(column_type_changed(sa.Column("value", sa.String(50)), sa.Column("value", sa.VARCHAR(50)), sqlite.dialect()))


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
