"""Project migrations against a real MySQL server: create, change, rename, adopt, recover, downgrade.

MYSQL_SERVER names the mysqld executable, else the one on PATH; without it the checks fail rather than skip.
"""

from __future__ import annotations

import unittest

import pymysql

from tests.migration_support import MigrationProjectTestCase
from tests.mysql_support import MySQLProcess, require_mysql_server

FRAMEWORK_APPS = ("oldman.auth", "oldman.apps.roles", "oldman.web.messages.notifications")
USER_MODEL = "oldman.auth.models.User"


class MySQLMigrationTests(MigrationProjectTestCase):
    """Run the public migration commands of one small project on an owned MySQL server."""

    server: MySQLProcess

    @classmethod
    def setUpClass(cls) -> None:
        cls.server = MySQLProcess(require_mysql_server())
        cls.addClassCleanup(cls.server.stop)

    def setUp(self) -> None:
        super().setUp()
        self.database = self.server.create_database()

    def database_url(self) -> str:
        return self.server.url(self.database)

    def column_types(self, table: str) -> dict[str, str]:
        """The column types MySQL reports for one table."""
        rows = self.server.query(self.database, f"SHOW COLUMNS FROM {table}")
        return {str(row[0]): row[1].decode() if isinstance(row[1], bytes) else str(row[1]) for row in rows}

    def tables(self) -> set[str]:
        """The table names in this test's database."""
        return {str(row[0]) for row in self.server.query(self.database, "SHOW TABLES")}

    def test_the_first_migrate_creates_the_framework_tables_and_nothing_is_left_to_generate(self) -> None:
        """Every command reads the state tables back; their boolean column returns as TINYINT(1)."""
        self.step(
            """
            class Shop(DatabaseModel):
                __tablename__ = "shop"
                id: Mapped[int] = mapped_column(primary_key=True)
            """,
            """
            result = migrate(project, Answers("first use", "all"))
            assert len(result.applied_revisions) == 3, result
            assert differences() == {("shop", "CreateTableOp", None)}, differences()
            generate()
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            """,
            framework_apps=FRAMEWORK_APPS,
            user_model_path=USER_MODEL,
        )
        self.assertLessEqual({"oldman_user", "oldman_role", "oldman_notification", "shop"}, self.tables())
        self.step(
            "",
            """
            for app in ("notifications", "roles", "auth"):
                downgrade(project, Answers(app, "base", enter=(app, "base")))
            """,
            framework_apps=FRAMEWORK_APPS,
            user_model_path=USER_MODEL,
        )
        self.assertEqual({"shop"}, {name for name in self.tables() if not name.startswith(("oldman_schema", "oldman_alembic", "oldman_migration"))})

    def test_changed_columns_run_in_both_directions(self) -> None:
        """A changed column is rendered with MySQL's own type, so the file has to import the dialect."""
        before = """
            class Shop(DatabaseModel):
                __tablename__ = "shop"
                id: Mapped[int] = mapped_column(sa.BigInteger, primary_key=True)
                name: Mapped[str] = mapped_column(sa.String(80), index=True)
                price: Mapped[object] = mapped_column(sa.Numeric(10, 2))
                active: Mapped[bool] = mapped_column(sa.Boolean, server_default=sa.true())
                hidden: Mapped[bool] = mapped_column(sa.Boolean, server_default=sa.false())
                note: Mapped[str | None] = mapped_column(sa.Text)
                created_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())
                seen_at: Mapped[dt.datetime] = mapped_column(server_default=sa.text("(CURRENT_TIMESTAMP)"))
                precise_at: Mapped[dt.datetime] = mapped_column(mysql.DATETIME(fsp=6), server_default=sa.text("CURRENT_TIMESTAMP(6)"))
        """
        after = (
            before.replace("String(80)", "String(200)")
            .replace("Numeric(10, 2)", "Numeric(12, 4)")
            .replace("server_default=sa.false()", "server_default=sa.true()")
            .replace("mapped_column(sa.Text)", "mapped_column(sa.String(500))")
        )
        self.step(
            before,
            """
            generate()
            migrate(project, Answers("first use", "all"))
            assert differences() == set(), differences()
            """,
        )
        self.step(
            after,
            """
            changed = {name for _app, _kind, name in differences()}
            assert changed == {"name", "price", "hidden", "note"}, differences()
            source = generate()
            assert source.count("from sqlalchemy.dialects import mysql\\n") == 1, source
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            """,
        )
        types = self.column_types("shop")
        self.assertEqual(("varchar(200)", "decimal(12,4)", "varchar(500)"), (types["name"], types["price"], types["note"]))
        self.step(before, """downgrade(project, Answers("shop", first_revision(), enter=("shop", first_revision())))""")
        types = self.column_types("shop")
        self.assertEqual(("varchar(80)", "decimal(10,2)", "text"), (types["name"], types["price"], types["note"]))

    def test_mysql_types_indexes_and_an_extended_user_survive_a_round_trip(self) -> None:
        """The structures a site moving from another framework's MySQL schema brings along."""
        self.step(
            """
            class Member(AbstractUser):
                phone: Mapped[str | None] = mapped_column(sa.String(32), index=True)
                member_until: Mapped[dt.datetime | None] = mapped_column(mysql.DATETIME(fsp=6))
            class Post(DatabaseModel):
                __tablename__ = "shop_post"
                __table_args__ = (
                    sa.Index("ft_shop_post_title", "title", mysql_prefix="FULLTEXT", mysql_with_parser="ngram"),
                    sa.CheckConstraint("score >= 0", name="ck_shop_post_score"),
                    sa.UniqueConstraint("author_id", "slug", name="uq_shop_post_author_slug"),
                )
                id: Mapped[int] = mapped_column(sa.BigInteger, primary_key=True, autoincrement=True)
                slug: Mapped[str] = mapped_column(sa.String(120, collation="utf8mb4_bin"))
                title: Mapped[str] = mapped_column(sa.String(200))
                body: Mapped[str] = mapped_column(mysql.MEDIUMTEXT)
                data: Mapped[dict] = mapped_column(sa.JSON)
                kind: Mapped[str] = mapped_column(sa.Enum("news", "film", name="post_kind"))
                score: Mapped[int]
                created_at: Mapped[dt.datetime] = mapped_column(mysql.DATETIME(fsp=6))
                author_id: Mapped[int] = mapped_column(sa.ForeignKey("oldman_user.id", ondelete="RESTRICT"))
                editor_id: Mapped[int | None] = mapped_column(sa.ForeignKey("oldman_user.id", ondelete="SET NULL"))
                owner_id: Mapped[int] = mapped_column(sa.ForeignKey("oldman_user.id", ondelete="CASCADE"))
            """,
            """
            migrate(project, Answers("first use", "all"))
            source = generate()
            for part in ("mysql.MEDIUMTEXT()", "mysql.DATETIME(fsp=6)", "collation='utf8mb4_bin'", "mysql_with_parser='ngram'", "ondelete='RESTRICT'"):
                assert part in source, (part, source)
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            engine = create_engine(project.database_url.replace("+aiomysql", "+pymysql"))
            with engine.connect() as connection:
                created = connection.exec_driver_sql("SHOW CREATE TABLE shop_post").one()[1]
            for part in ("COLLATE utf8mb4_bin", "datetime(6)", "mediumtext", "FULLTEXT KEY", "ngram", "ck_shop_post_score", "ON DELETE SET NULL"):
                assert part in created, (part, created)
            downgrade(project, Answers("shop", "base", enter=("shop", "base")))
            """,
            framework_apps=FRAMEWORK_APPS,
            user_model_path="shop.models.Member",
        )
        self.assertNotIn("shop_post", self.tables())
        self.assertNotIn("phone", self.column_types("oldman_user"))

    def test_defaults_types_and_checks_are_compared_as_mysql_stores_them(self) -> None:
        """MySQL writes 0 as 0.00, true as 1 and NOT (stock > 9) as stock <= 9; none of it is a change of the model."""
        models = """
            class Shop(DatabaseModel):
                __tablename__ = "shop"
                __table_args__ = (
                    sa.CheckConstraint("NOT (stock > 9)", name="ck_shop_stock"),
                    sa.CheckConstraint("kind != 'a' AND (stock > 0 OR price > 0)", name="ck_shop_kind"),
                )
                id: Mapped[int] = mapped_column(primary_key=True)
                kind: Mapped[str] = mapped_column(sa.String(20, collation="utf8mb4_bin"), server_default="x")
                stock: Mapped[int] = mapped_column(server_default="0")
                price: Mapped[object] = mapped_column(sa.Numeric(10, 2), server_default="0")
                active: Mapped[bool] = mapped_column(sa.Boolean(create_constraint=True, name="ck_shop_active"), server_default=sa.true())
                since: Mapped[dt.datetime] = mapped_column(server_default="2020-01-01 00:00:00")
            sa.CheckConstraint(Shop.__table__.c.price >= 0, name="ck_shop_price")
            class Total(DatabaseModel):
                __tablename__ = "total"
                id: Mapped[int] = mapped_column(primary_key=True)
                stock: Mapped[int] = mapped_column(server_default="0")
                total: Mapped[int | None] = mapped_column(sa.Computed("stock + 1"))
        """
        self.step(models, """generate(); migrate(project, Answers("first use", "all")); assert differences() == set(), differences()""")
        self.step(
            models.replace('server_default="0")\n                active', 'server_default="0.5")\n                active').replace(
                "2020-01-01", "2021-01-01"
            ),
            """changed = differences(); assert {name for _app, _kind, name in changed} == {"price", "since"}, changed""",
        )
        self.step(
            models.replace('"shop"', '"store"').replace("ck_shop", "ck_store"),
            """
            source = generate(confirm=True)
            assert "op.rename_table('shop', 'store')" in source, source
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            """,
        )

    def test_a_column_renamed_with_another_type_gets_both(self) -> None:
        """INTEGER and INTEGER UNSIGNED, LONGTEXT and JSON are the same to Alembic; the rename used to keep the old type."""
        models = """
            class Shop(DatabaseModel):
                __tablename__ = "shop"
                id: Mapped[int] = mapped_column(primary_key=True)
                stock: Mapped[int] = mapped_column(sa.Integer)
                data: Mapped[str] = mapped_column(mysql.LONGTEXT)
        """
        self.step(models, """generate(); migrate(project, Answers("first use", "all"))""")
        self.step(
            models.replace("stock:", "amount:").replace("sa.Integer)", "mysql.INTEGER(unsigned=True))"),
            """generate(confirm=True); migrate(project, Answers("all"))""",
        )
        self.step(
            models.replace("stock:", "amount:")
            .replace("sa.Integer)", "mysql.INTEGER(unsigned=True))")
            .replace("data:", "payload:")
            .replace("mysql.LONGTEXT", "sa.JSON"),
            """generate(confirm=True); migrate(project, Answers("all")); assert differences() == set(), differences()""",
        )
        self.assertEqual({"id": "int", "amount": "int unsigned", "payload": "json"}, self.column_types("shop"))

    def test_indexes_that_foreign_keys_use_can_be_changed_and_dropped(self) -> None:
        """MySQL refuses to drop the only index a foreign key can use, whether the key goes away or stays."""
        tables: tuple[str, ...] = (
            "dropped_column",
            "renamed_column",
            "no_index",
            "unique_constraint",
            "unique_index",
            "no_key",
            "plain_column",
            "dropped_table",
        )
        bare: tuple[str, ...] = ("bare_no_key", "bare_renamed_column", "bare_dropped_column", "bare_other_rule")
        column = 'owner_id: Mapped[int] = mapped_column(sa.ForeignKey("shop_owner.id", ondelete="CASCADE"), index=True)'
        changed = {
            "dropped_column": "",
            "renamed_column": column.replace("owner_id:", "holder_id:"),
            "no_index": column.replace(", index=True", ""),
            "unique_constraint": column.replace("index=True", "unique=True"),
            "unique_index": column.replace("index=True", "index=True, unique=True"),
            "no_key": "owner_id: Mapped[int] = mapped_column(index=True)",
            "plain_column": "owner_id: Mapped[int]",
            "bare_no_key": "owner_id: Mapped[int]",
            "bare_renamed_column": column.replace("owner_id:", "holder_id:").replace(", index=True", ""),
            "bare_dropped_column": "",
            "bare_other_rule": column.replace(", index=True", "").replace("CASCADE", "RESTRICT"),
        }

        def models(columns: dict[str, str]) -> str:
            owner = 'class Owner(DatabaseModel):\n    __tablename__ = "shop_owner"\n    id: Mapped[int] = mapped_column(primary_key=True)\n'
            return owner + "".join(
                f'class T{index}(DatabaseModel):\n    __tablename__ = "{table}"\n    id: Mapped[int] = mapped_column(primary_key=True)\n    {line}\n'
                for index, (table, line) in enumerate(columns.items())
            )

        before = models({table: column if table in tables else column.replace(", index=True", "") for table in (*tables, *bare)})
        self.step(before, """generate(); migrate(project, Answers("first use", "all")); assert differences() == set(), differences()""")
        self.server.query(self.database, "INSERT INTO shop_owner (id) VALUES (1)")
        # A dropped column comes back without values, so rows would keep its foreign key from returning.
        for table in {*tables, *bare} - {"dropped_column", "bare_dropped_column"}:
            self.server.query(self.database, f"INSERT INTO {table} (owner_id) VALUES (1)")
        self.step(
            models(changed),
            """
            generate(confirm=True, enter=("dropped_table", "bare_dropped_column.owner_id", "dropped_column.owner_id"))
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            """,
        )
        self.assertEqual([(1,)], self.server.query(self.database, "SELECT holder_id FROM renamed_column"))
        self.assertEqual({"renamed_column", "no_index", "unique_constraint", "unique_index", "bare_renamed_column"}, self.cascading_tables())
        self.step(before, """downgrade(project, Answers("shop", first_revision(), enter=("shop", first_revision())))""")
        self.assertEqual({*tables, *bare}, self.cascading_tables())
        self.step(before, """keep_first_revision(); assert differences() == set(), differences()""")

    def cascading_tables(self) -> set[str]:
        """The tables whose foreign key still deletes their rows with the owner."""
        rows = self.server.query(
            self.database,
            "SELECT table_name FROM information_schema.referential_constraints WHERE constraint_schema = DATABASE() AND delete_rule = 'CASCADE'",
        )
        return {str(row[0]) for row in rows}

    def test_names_too_long_for_mysql_are_shortened(self) -> None:
        """MySQL allows 64 characters; the shortened names are in the migration, so they can be dropped and restored."""
        owner = """
            class Owner(DatabaseModel):
                __tablename__ = "shop_owner"
                id: Mapped[int] = mapped_column(primary_key=True)
            class Shop(DatabaseModel):
                __tablename__ = "shop_with_a_rather_long_table_name"
                id: Mapped[int] = mapped_column(primary_key=True)
        """
        table = "shop_with_a_rather_long_table_name"
        code, holder = "a_rather_long_column_name_for_the_code", "a_rather_long_column_name_for_the_owner"
        constrained = f"""{owner}
                {code}: Mapped[str] = mapped_column(sa.String(20), unique=True)
                {holder}: Mapped[int] = mapped_column(sa.ForeignKey("shop_owner.id"))
        """
        plain = f"""{owner}
                {code}: Mapped[str] = mapped_column(sa.String(20))
                {holder}: Mapped[int] = mapped_column()
        """
        names = f"SELECT constraint_name FROM information_schema.table_constraints WHERE table_name = '{table}' AND constraint_type != 'PRIMARY KEY' AND constraint_schema = DATABASE()"
        self.step(constrained, """generate(); migrate(project, Answers("first use", "all")); assert differences() == set(), differences()""")
        created = set(self.server.query(self.database, names))
        self.assertEqual([60, 60], [len(str(row[0])) for row in created], created)
        self.step(plain, """generate(); migrate(project, Answers("all")); assert differences() == set(), differences()""")
        self.assertEqual([], self.server.query(self.database, names))
        self.step(constrained, """downgrade(project, Answers("shop", first_revision(), enter=("shop", first_revision())))""")
        self.assertEqual(created, set(self.server.query(self.database, names)))

    def test_a_percent_sign_is_stored_once(self) -> None:
        """The driver formats with %, so Alembic doubles it in SQL text; the migration has to hold the text itself."""
        self.step(
            """
            class Shop(DatabaseModel):
                __tablename__ = "shop"
                __table_args__ = (sa.CheckConstraint("rate <> '100%'", name="ck_rate"),)
                id: Mapped[int] = mapped_column(primary_key=True)
                rate: Mapped[str] = mapped_column(sa.String(20), server_default=sa.text("'5%'"))
                label: Mapped[str] = mapped_column(sa.String(20), server_default="a%%b")
            """,
            """generate(); migrate(project, Answers("first use", "all")); assert differences() == set(), differences()""",
        )
        self.server.query(self.database, "INSERT INTO shop (id) VALUES (1)")
        self.assertEqual([("5%", "a%%b")], self.server.query(self.database, "SELECT rate, label FROM shop"))
        with self.assertRaises(pymysql.err.OperationalError):
            self.server.query(self.database, "INSERT INTO shop (id, rate) VALUES (2, '100%')")

    def test_two_percent_signs_stay_two_in_both_directions(self) -> None:
        """A migration is rendered once per direction, and each time the signs may be put right only once."""

        def shop(default: str) -> str:
            return f"""
            class Shop(DatabaseModel):
                __tablename__ = "shop"
                id: Mapped[int] = mapped_column(primary_key=True)
                rate: Mapped[str] = mapped_column(sa.String(20), server_default=sa.text("'{default}'"))
            """

        self.step(shop("50%%"), """generate(); migrate(project, Answers("first use", "all")); assert differences() == set(), differences()""")
        self.step(shop("a"), """up, down = generate().split("def downgrade"); assert "50%%" in down and "50%%%" not in down, down""")

    def test_a_server_that_requires_primary_keys_can_be_used(self) -> None:
        """Some hosted servers refuse every table without a primary key, a temporary one included."""
        self.server.query(None, "SET GLOBAL sql_require_primary_key = ON")
        self.addCleanup(self.server.query, None, "SET GLOBAL sql_require_primary_key = OFF")
        self.step(self.RENAMED, """generate(); migrate(project, Answers("first use", "all")); assert differences() == set(), differences()""")
        self.step(
            self.RENAMED.replace("price:", "cost:"),
            """
            assert "new_column_name='cost'" in generate(confirm=True)
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            """,
        )

    RENAMED = """
        class Owner(DatabaseModel):
            __tablename__ = "shop_owner"
            id: Mapped[int] = mapped_column(primary_key=True)
        class Shop(DatabaseModel):
            __tablename__ = "shop"
            __table_args__ = (sa.UniqueConstraint("code", name="uq_code"), sa.CheckConstraint("stock >= 0", name="ck_stock"))
            id: Mapped[int] = mapped_column(primary_key=True)
            code: Mapped[str] = mapped_column(sa.String(32))
            price: Mapped[object] = mapped_column(sa.Numeric(10, 2))
            active: Mapped[bool] = mapped_column(sa.Boolean, server_default=sa.true())
            stock: Mapped[int]
            owner_id: Mapped[int] = mapped_column(sa.ForeignKey("shop_owner.id", ondelete="CASCADE"), index=True)
            buyer_id: Mapped[int | None] = mapped_column(sa.ForeignKey("shop_owner.id"))
            created_at: Mapped[dt.datetime] = mapped_column(server_default=sa.func.now())
    """

    def test_a_failed_revision_says_that_a_part_of_it_may_have_run(self) -> None:
        """MySQL commits every DDL statement, so what came before the failing one stays."""
        self.step(self.RENAMED, """generate(); migrate(project, Answers("first use", "all"))""")
        self.step(
            self.RENAMED
            + """
            class City(DatabaseModel):
                __tablename__ = "city"
                id: Mapped[int] = mapped_column(primary_key=True)
            """,
            r"""
            path = make_migration(project, Answers("shop")).path
            source = path.read_text(encoding="utf-8")
            path.write_text(source.replace("\n\n\ndef downgrade", "\n    op.execute('SELECT * FROM missing_table')\n\n\ndef downgrade"), encoding="utf-8")
            try:
                migrate(project, Answers("all"))
            except Exception as exc:
                assert "missing_table" in str(exc), exc
                assert any("partial DDL" in note for note in getattr(exc, "__notes__", ()))
            else:
                raise AssertionError("failing revision succeeded")
            """,
        )
        self.assertIn("city", self.tables())
        self.assertEqual(1, len(self.server.query(self.database, "SELECT version_num FROM oldman_alembic_version")))

    def test_a_renamed_column_keeps_its_data_and_its_type(self) -> None:
        self.step(self.RENAMED, """generate(); migrate(project, Answers("first use", "all"))""")
        self.fill_shop()
        self.step(
            self.RENAMED.replace("active: Mapped", "visible: Mapped"),
            """
            source = generate(confirm=True)
            assert "new_column_name='visible'" in source, source
            assert "type_=" not in source, source
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            """,
        )
        self.assertEqual([(0,)], self.server.query(self.database, "SELECT visible FROM shop"))

    def test_a_renamed_table_is_recognised_and_keeps_its_data(self) -> None:
        """MySQL reports booleans, checks, unique keys and foreign-key indexes in its own words."""
        self.step(self.RENAMED, """generate(); migrate(project, Answers("first use", "all"))""")
        self.fill_shop()
        self.step(
            self.RENAMED.replace('__tablename__ = "shop"\n', '__tablename__ = "shop_store"\n')
            .replace("uq_code", "uq_store")
            .replace("ck_stock", "ck_store"),
            """
            source = generate(confirm=True)
            assert "op.rename_table('shop', 'shop_store')" in source, source
            assert "op.drop_table" not in source and "op.create_table" not in source, source
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            """,
        )
        self.assertEqual([("a", 0)], self.server.query(self.database, "SELECT code, active FROM shop_store"))
        self.step(
            self.RENAMED,
            """
            downgrade(project, Answers("shop", first_revision(), enter=("shop", first_revision())))
            keep_first_revision()
            assert differences() == set(), differences()
            """,
        )
        self.assertEqual([("a", 0)], self.server.query(self.database, "SELECT code, active FROM shop"))

    def test_renaming_a_table_leaves_the_foreign_keys_that_point_to_it_alone(self) -> None:
        self.step(self.RENAMED, """generate(); migrate(project, Answers("first use", "all"))""")
        self.fill_shop()
        self.step(
            self.RENAMED.replace("shop_owner", "owner"),
            """
            source = generate(confirm=True)
            assert "op.rename_table('shop_owner', 'owner')" in source, source
            assert "foreignkey" not in source and "foreign_key" not in source, source
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            """,
        )
        self.step(
            self.RENAMED,
            """
            downgrade(project, Answers("shop", first_revision(), enter=("shop", first_revision())))
            keep_first_revision()
            assert differences() == set(), differences()
            """,
        )

    def test_foreign_keys_changed_beside_a_rename_run_in_both_directions(self) -> None:
        """On the way back a foreign key can only return once the table it points to has its old name again."""
        column = 'owner_id: Mapped[int] = mapped_column(sa.ForeignKey("shop_owner.id", ondelete="CASCADE"), index=True)'
        changed = {
            "no_index": column.replace(", index=True", ""),
            "other_rule": column.replace("CASCADE", "RESTRICT"),
            "no_key": "owner_id: Mapped[int] = mapped_column(index=True)",
            "renamed_column": column.replace("owner_id:", "holder_id:"),
        }

        def models(columns: dict[str, str]) -> str:
            tables = {"shop_owner": "code: Mapped[str] = mapped_column(sa.String(9), unique=True)", **columns}
            tables["node"] = 'parent_id: Mapped[int | None] = mapped_column(sa.ForeignKey("node.id"), index=True)'
            return "".join(
                f'class T{index}(DatabaseModel):\n    __tablename__ = "{table}"\n    id: Mapped[int] = mapped_column(primary_key=True)\n    {line}\n'
                for index, (table, line) in enumerate(tables.items())
            )

        before = models(dict.fromkeys(changed, column))
        self.step(before, """generate(); migrate(project, Answers("first use", "all")); assert differences() == set(), differences()""")
        self.step(
            models(changed).replace("shop_owner", "owner").replace('"node', '"tree'),
            """
            source = generate(confirm=True)
            assert "op.rename_table('shop_owner', 'owner')" in source and "op.rename_table('node', 'tree')" in source, source
            migrate(project, Answers("all"))
            assert differences() == set(), differences()
            """,
        )
        self.assertEqual({"no_index", "renamed_column"}, self.cascading_tables())
        self.step(
            before,
            """
            downgrade(project, Answers("shop", first_revision(), enter=("shop", first_revision())))
            keep_first_revision()
            assert differences() == set(), differences()
            """,
        )
        self.assertEqual(set(changed), self.cascading_tables())

    def test_an_existing_table_can_be_adopted(self) -> None:
        """An exact table made elsewhere is taken over without running CREATE."""
        self.step(self.RENAMED, "")
        self.server.query(self.database, "CREATE TABLE shop_owner (id INTEGER NOT NULL AUTO_INCREMENT PRIMARY KEY)")
        self.server.query(
            self.database,
            "CREATE TABLE shop (id INTEGER NOT NULL AUTO_INCREMENT PRIMARY KEY, code VARCHAR(32) NOT NULL, price NUMERIC(10, 2) NOT NULL, "
            "active BOOL NOT NULL DEFAULT true, stock INTEGER NOT NULL, owner_id INTEGER NOT NULL, buyer_id INTEGER, created_at DATETIME NOT NULL DEFAULT now(), "
            "CONSTRAINT uq_code UNIQUE (code), CONSTRAINT ck_stock CHECK (stock >= 0), INDEX ix_shop_owner_id (owner_id), "
            "FOREIGN KEY (owner_id) REFERENCES shop_owner (id) ON DELETE CASCADE, FOREIGN KEY (buyer_id) REFERENCES shop_owner (id))",
        )
        self.fill_shop()
        self.step(
            self.RENAMED,
            """
            source = generate("adopt")
            assert "oldman_adoption_tables" in source, source
            assert "'shop_ibfk_1'" in source and "'shop_ibfk_2'" in source, "an empty database has to get the same names: " + source
            migrate(project, Answers("first use", "all"))
            assert differences() == set(), differences()
            """,
        )
        self.assertEqual([("a", 0)], self.server.query(self.database, "SELECT code, active FROM shop"))

    def test_a_refused_adoption_can_be_asked_about_again(self) -> None:
        """MySQL cannot take back a created table, so the first migrate asks before it creates its own."""
        shop = """
            class Shop(DatabaseModel):
                __tablename__ = "shop"
                id: Mapped[int] = mapped_column(primary_key=True)
        """
        self.server.query(self.database, "CREATE TABLE shop (id INTEGER NOT NULL AUTO_INCREMENT PRIMARY KEY)")
        self.step(
            shop,
            """
            from oldman.db.migrations.revisions import AdoptionRevisionError

            assert "oldman_adoption_tables" in generate("adopt")
            try:
                migrate(project, Answers("first use", "all", confirm=False))
            except AdoptionRevisionError:
                pass
            else:
                raise AssertionError("a refused adoption was executed")
            """,
        )
        self.assertEqual({"shop"}, self.tables())
        self.step(shop, """migrate(project, Answers("first use", "all")); assert differences() == set(), differences()""")

    def test_a_table_whose_check_means_something_else_is_not_adopted(self) -> None:
        """Only the parentheses differ, but the database would accept rows the model forbids."""
        self.step("", "")
        self.server.query(
            self.database,
            "CREATE TABLE shop (id INTEGER NOT NULL AUTO_INCREMENT PRIMARY KEY, a INTEGER NOT NULL, b INTEGER NOT NULL, c INTEGER NOT NULL, "
            "CONSTRAINT ck_shop CHECK ((a > 0 AND b > 0) OR c > 0))",
        )
        self.step(
            """
            class Shop(DatabaseModel):
                __tablename__ = "shop"
                __table_args__ = (sa.CheckConstraint("a > 0 AND (b > 0 OR c > 0)", name="ck_shop"),)
                id: Mapped[int] = mapped_column(primary_key=True)
                a: Mapped[int]
                b: Mapped[int]
                c: Mapped[int]
            """,
            """
            from oldman.db.migrations.autogenerate import MigrationAdoptionConflict
            try:
                generate("adopt")
            except MigrationAdoptionConflict as error:
                assert "check constraints differ" in str(error), error
            else:
                raise AssertionError("the table was adopted")
            """,
        )

    def test_lost_state_is_rebuilt_from_the_existing_tables(self) -> None:
        self.step(self.RENAMED, """generate(); migrate(project, Answers("first use", "all"))""")
        for table in ("oldman_schema_registry", "oldman_alembic_version", "oldman_migration_owner"):
            self.server.query(self.database, f"DROP TABLE {table}")
        self.step(
            self.RENAMED,
            """
            result = migrate(project, Answers("state lost", enter=(project.project_name, "recover migration state")))
            assert result.recovered, result
            assert differences() == set(), differences()
            """,
        )

    def fill_shop(self) -> None:
        """One inactive shop, so a lost or default value would show."""
        self.server.query(self.database, "INSERT INTO shop_owner (id) VALUES (1)")
        self.server.query(self.database, "INSERT INTO shop (code, price, active, stock, owner_id) VALUES ('a', 1.5, 0, 3, 1)")


if __name__ == "__main__":
    unittest.main()
