"""Which imports a generated revision needs."""

from __future__ import annotations

import unittest
from typing import Any

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import ops
from sqlalchemy.dialects import postgresql

from oldman.db.migrations.revisions import _render_operations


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
