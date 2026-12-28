# Project database migrations

Oldman reads project configuration, loads models, manages each App's migration directory, and then calls Alembic. The output remains readable Python revisions. Users do not need to write alembic.ini, env.py, asynchronous engine wiring, or version_locations. The framework does not modify the database automatically at service startup.

Agents: before writing code, read the [data and files guide](../agents/data-and-files.md). It says which interface the task needs, how to wire it and what counts as done.

## Commands and scope

Run these commands at the application project root containing pyproject.toml, services/, and data/:

```sh
./run.sh db makemigrations
./run.sh db migrate
./run.sh db status
./run.sh db history
```

| Command | Purpose |
| --- | --- |
| `makemigrations` | Compares current models with the actual database; interactively selects the App and rename/deletion intent, then generates one candidate revision |
| `migrate` | Shows pending branches and lets you select all Apps or one App, applying dependencies as well |
| `status` | Reads the database owner, internal-table status, and each App's current revision, heads, and pending revisions without modifying them |
| `history` | Shows migration source history without connecting to the database; still requires valid project configuration and loadable models |
| `downgrade` | Interactively selects an App and a target revision/base, then runs reverse operations after confirmation; may delete data |
| `retire` | Interactively removes an App's migration-management records while retaining its tables; does not uninstall business code |

These are project commands, not `web db`. The target App and destructive intent are selected interactively in a real terminal. There are no --app, --empty, --rename-table, --yes, or separate merge commands. Pipes and non-TTY input fail when an answer is required. Do not treat disabling interactive safety checks as a deployment option. When nothing is pending, the command reports that normally without forcing a new file or DDL.

Once the database is initialized and no special recovery or adoption decisions are needed, non-interactive migrate applies all pending branches by default and can be used in deployment. An interactive terminal offers scope selection instead. This does not permit unattended confirmation of first-time setup or state recovery.

## Which services make up a project

The migration entry point reads actual services identified in `services/*.py` and their corresponding `data/<filename>_settings.yaml` files without importing or starting those services. Each actual service must have its default YAML file. Alternative files used by tests are excluded from this set.

It reads only schema-related apps, database.url, and app_settings.auth.user_model settings. It does not bind full runtime Settings or initialize Sessions, SSE, Redis, or Web. Model/App metadata imports must still follow the loading contract and must not start external resources as an import side effect.

All nonempty database.url values must be **exactly identical strings**. Services without a database supply no URL, but their registered Apps still belong to the project's combined App set. The framework does not resolve whether two URLs ultimately identify the same database and does not support migrating multiple databases in one project.

`[tool.oldman].migration_apps` can add App packages whose migrations are still needed even though no service currently enables them. It does not replace actual Auth configuration. Normally, maintain only service apps lists rather than keeping a second list for every App.

App order does not determine database dependency order. The generator analyzes actual table foreign keys for structural dependencies. The executor looks at down_revision and depends_on first, and runs those that do not depend on each other in the order of the `Create Date` in each file, rather than inferring execution order from YAML order.

## One project owns database maintenance

The scaffold generates a stable `[tool.oldman].project_id` UUID in pyproject.toml; commit it with the source. A database has one migration-maintenance project. Its owner is recorded on the first migration, and projects with other project_id values cannot take over its migrations.

When API and Web are separate code projects sharing one database, choose one project to maintain the entire schema. The other can access the database normally but must not independently run migrations for "its own tables." Do not copy the owner UUID to bypass this restriction or try to transfer ownership merely by changing the project name.

Internal records use three tables:

| Table | Stored data |
| --- | --- |
| oldman_migration_owner | UUID and name of the project maintaining the schema |
| oldman_alembic_version | Standard Alembic current-revision state |
| oldman_schema_registry | Table ownership, managed status, and the revision that changed ownership |

These names are reserved by the framework. Do not declare them as business models or manage them through fixtures.

## Generate, inspect, and apply separately

1. Change a registered App's models.
2. Ensure the database has applied every migration head in the existing source before running makemigrations. A new project with no revisions can generate its first one. If the source already has migrations but the database is uninitialized, run migrate first.
3. If several Apps have changed, select one interactively. Only that App's migration is written in one run. Generate and apply migrations in dependency order before proceeding to later Apps.
4. Read the generated file and inspect upgrade, downgrade, constraints, defaults, and effects on existing data.
5. Run migrate separately. Production deployments apply committed migrations; they do not regenerate model differences on site.

An App's default directory is `<package>/migrations/`. AppConfig.migrations_module can select another relative module. Revisions live directly in that package, without a per-App env.py or extra versions directory. Each App has its own branch. The initial revision uses the App label in branch_labels; later down_revision values point to the previous revision on that branch.

The following migrations get `depends_on` automatically, so they wait for the current head of other Apps:

- Adding a foreign key that points to another App: it waits for that App. When the foreign key points to an extension column of a custom User, it also waits for the App that adds that column.
- Adding extension columns to `oldman_user`: it waits for Auth.

While an App that depends on it is still there, the other App cannot be retired (`retire`) or downgraded to before that head; first downgrade or `retire` the App that depends on it.

`migrate` runs the pending migrations in the order of the `Create Date` at the top of each file, and whatever `down_revision` and `depends_on` name always runs first. The database must have applied all existing migrations when a migration is generated, so the migrations of your own project, sorted by date, are in the order in which the database was actually changed, and an empty database can follow that order too. Therefore:

- Do not change or delete the `Create Date` line, except as in the next item. A handwritten file without this line runs right after the migrations it depends on.
- The date of a third-party App's migration is when its author generated it, which may be earlier than when you added the App to your project. If a new version of it renames or drops a table that your older migrations still need, an existing database upgrades as usual, but an empty database runs that migration of the App first and then reports that the table does not exist (on SQLite, if it is a rename, `migrate` reports no error, your foreign key points to a table that does not exist, and the error appears only at the next `makemigrations`). In this case, change the `Create Date` of those older migrations of yours to before the date of that migration, and keep their order among themselves.
- Choose `all` on an empty database. If you choose only one App, only its migrations and those they depend on run, so it may drop a table that an older migration of another App still needs.
- When several Apps have had foreign keys between them, downgrade in the reverse order: the one changed later goes back first. Otherwise, when the foreign key is added back, the table it points to may already be gone, and the database reports an error.

If the target App has no migrations, has not reached its head, or has multiple heads, resolve that App first. Reordering apps does not resolve a missing dependency.

If development branches create multiple heads in one App, makemigrations first asks whether to generate a standard merge revision; it only writes the file. migrate does not generate merges for users. When installing a third-party package, choose a version whose author has merged its heads.

`makemigrations` does not notice the changes below. When they are the only ones, it finds nothing to do; together with other changes, they are missing from the generated file:

- Adding, changing, or removing a CHECK constraint on an existing table, including the one that follows from adding or removing values of `sa.Enum(..., native_enum=False, create_constraint=True)`. New tables are not affected: the model's CHECK constraints are created with the table.
- Changing the collation of a column, for example `sa.String(20, collation="NOCASE")`.

Write these changes into a migration yourself. Otherwise an existing database keeps the old constraint, while tables created from the model have the new one. When nothing else changed, generate an empty revision first (see the next paragraph) and write the operations into it. SQLite cannot change a constraint in place, so use `batch_alter_table`, which also works on the other databases:

```python
def upgrade() -> None:
    with op.batch_alter_table("shop_item") as batch:
        batch.create_check_constraint("ck_shop_item_amount", "amount > 0")


def downgrade() -> None:
    with op.batch_alter_table("shop_item") as batch:
        batch.drop_constraint("ck_shop_item_amount", type_="check")
```

With no schema changes, you can interactively generate an empty revision for handwritten operations. No extra --empty option is required. The framework does not generate data-conversion logic. Review handwritten data operations and verify their rollback yourself. Do not make migrations depend on business ORM class definitions that change over time.

Migration files can be written only for writable Apps within the current project's source. Packages in site-packages or outside the project can only supply migrations to read and apply. To maintain a third-party App, work in its source project rather than forcing writes into an installed dependency.

## Renames, deletions, and external tables

To rename a table, first change only its name while retaining its structure. makemigrations compares old managed tables with new tables and asks whether you intend a rename. Confirmation generates RenameTable and updates ownership records; it **does not DROP and recreate the table**. The database updates foreign keys in other tables that point to it on its own; they do not appear in the migration. Tables with foreign keys to each other can be renamed together; you are asked about each one. If you confirm only one of them and the table it points to has not been confirmed as renamed, generation is refused. Separate renaming from complex schema changes. If a rename cannot be identified, do not force it through by confirming deletion.

To rename a column, change its model declaration and run the same makemigrations command. A single add/delete pair prompts for a rename; with multiple candidates, you select the correspondence. A confirmed rename generates ALTER/rename instead of discarding the old column's data. Still inspect generated type, default, and constraint changes, especially when existing values cannot be converted.

To actually delete a managed table or column, enter the full table name or `table.column` to confirm. Exiting, empty input, or a mismatch does not produce a confirmed deletion. Generating the file does not delete data; migrate changes the database. Do not treat this confirmation as a recycle bin that can recover business data.

The database may contain tables owned by other systems:

- Tables without a current model or framework-managed record are treated as external and ignored, rather than deleted automatically.
- For ORM access without Oldman schema management, set `Meta.managed = False`. Business rules and database accounts still determine access permissions.
- If a formerly managed model becomes managed=False, generate and apply an ownership-release migration, retaining the physical table. Do not simply delete the model and assume its historical records disappear too.
- If a current managed model's table already exists but is unregistered, the command asks whether to keep it external, adopt it, or cancel. To keep it external, change the model's Meta first. Adoption generates a dedicated adoption revision.

An adoption revision can create the table in an empty database. If the table exists and matches the current model, confirmation skips CREATE and records ownership only. A schema mismatch is rejected; do not pretend it is synchronized. Generated upgrade/downgrade functions include consistency checks. **Do not directly edit the function bodies in this adoption file**; create a separate ordinary revision for additional operations.

When adopting a table created elsewhere, for unique constraints and foreign keys that are not named in the model, the adoption file copies their real names from the database, and replaying it on an empty database produces the same names. A unique constraint named in the model must have the same name as the one in the database; otherwise it counts as a schema mismatch and adoption is rejected. A foreign key with a different name can still be adopted, but the database keeps its original name, replaying on an empty database produces the name in the model, and a later migration that alters or drops this foreign key can run on only one of the two; so if you write a name, write the one in the database. SQLite allows constraints without names: such a table can be adopted, but a later migration that changes that constraint may fail with `Constraint must have a name`, and you have to rebuild the table by hand.

Managed tables currently do not support explicit SQL schemas: Table.schema must be None. Do not confuse a schema name with a database connection URL, App label, or Python package name.

## Order of foreign key operations

A generated migration always removes the foreign keys to be dropped first, then drops tables, renames tables, and creates new tables, then changes columns and indexes of existing tables, and only at the end adds the new foreign keys; a downgrade runs in the reverse order. So one migration can drop a table together with the foreign keys pointing to it, can point a new table to a column that is only added or renamed in this migration, or can create two tables that point to each other (`use_alter=True` is optional). When you split a column out into a new table, write the statement that moves the data between creating the new table and dropping the old column.

Some changes are blocked by a foreign key that has not itself changed. The migration removes it first and adds it back unchanged afterwards. The database checks the data of the whole table when adding it back, which takes a while on a large table:

- Replacing the unique constraint or unique index that the foreign key points to (MySQL, PostgreSQL).
- Changing the column type at either end of the foreign key; both ends must be changed together. On MySQL any type change counts, for example a primary key from `Integer` to `BigInteger`; on PostgreSQL this is needed only when changing to a different kind of type, for example numbers to text.
- Dropping or replacing the index on the foreign key's own column (MySQL).

This happens only when the table holding the foreign key is managed by the same App; a foreign key that the App adds to a custom User counts too. External tables with `managed = False` are not handled by migrations, so you have to deal with their foreign keys yourself.

PostgreSQL does not convert text back to numbers automatically: a migration that changes a column from numbers to text runs, but the downgrade reports `cannot be cast automatically`; for the opposite change, the upgrade already fails with it. Handwrite `postgresql_using="column_name::integer"` in the file's `alter_column`.

If the foreign key is on another App's table, running the migration reports the database's error, and the change takes three steps. On SQLite, renaming a column may succeed, and `NoReferencedColumnError` appears only when you generate a migration later; this also takes three steps. For example, a table in `stock` points to a table in `shop`, and you now want to change the `shop` end:

1. While the models are still unchanged, generate an empty revision for `stock`, handwrite the removal of the foreign key (adding it back in the downgrade), and run it.
2. Change the models on both sides, generate the `shop` migration, and run it.
3. Generate the `stock` migration, which adds the foreign key back automatically, and run it.

## Migrations for User extensions

All services enabling Auth select the same concrete class through app_settings.auth.user_model; an omitted value uses the default User. Listing Auth only in migration_apps, without a real service enabling Auth, is not a valid configuration.

Auth owns the `oldman_user` table and its core structure. The App containing the selected custom User manages extension columns, indexes, and constraints. A custom class inherits AbstractUser and must not override the framework's core structure. Base and extension migrations live with their respective Apps. Extension foreign keys still use `oldman_user.id`.

In a new project, first apply Auth's base migrations with the default User configuration. Then register the custom User App, switch user_model, and generate extension migrations. Existing projects should apply current heads before modifying models.

When a managed App has no initial revision (a newly added App with models, or a custom User extension without generated migrations), migrate does not silently skip it. Behavior depends on the database:

- If the database is at current heads with no other pending migrations, it refuses and asks you to run `makemigrations` and select this App first.
- If other Apps have pending migrations (a never-migrated database or new migrations from a framework upgrade), `makemigrations` cannot yet run because it requires the database to be at heads. In a terminal, migrate first asks whether to apply only the other Apps' migrations. After confirmation, it applies them and instructs you to run `makemigrations`, then `migrate`. Without a terminal, it refuses and explains that a terminal is required.
- If a third-party App lacks migrations, it always refuses. Install a version that includes migrations.

Do not create a second user table, automatically switch database table names, or copy the default User's migrations into a business App to work around this.

## Downgrades, retirement, and state recovery

downgrade shows the target and impact, checks whether other applied Apps depend on revisions being undone, and then requires confirmation. If another migration command changes the database while they wait for the answer, migrate, downgrade, retire, and state recovery all stop without making any changes; just run the command again. downgrade runs the downgrade functions of the revisions but does not guarantee recovery of deleted historical data. If models remain at the newer version after a downgrade, the next generation may propose upgrading again. Project maintainers are responsible for switching back to the corresponding model version as instructed.

retire retains tables and removes only the selected App's migration state/ownership. Applied dependencies may block it. Afterwards, follow the output instructions to remove the App from relevant service settings or migration_apps. Do not delete migration files before running retire: the executor may then be unable to resolve the database's current version.

If all internal state tables are missing, migrate shows database table and source revision counts, then asks whether this is first-time use or lost state. If only some internal tables are missing, it enters recovery. Recovery does not rebuild the business database:

1. Current managed tables must exist, and their actual structure must match current models.
2. It shows the table ownership to restore, source heads, and retained external tables. For unmanaged models, it asks whether they were always external or were previously released.
3. The user explicitly confirms by entering the project name and `recover migration state`.
4. Only framework-internal state is rebuilt and stamped to source heads; no business migration DDL runs.

Recovery cannot prove that handwritten data operations or empty migrations ever ran. For a schema mismatch, maintainers must first reconcile the schema or restore a reliable backup before retrying. Do not select "first-time use" to hide accidentally deleted state or fabricate version rows.

One `migrate` or `downgrade` run executes in a single transaction. On SQLite and PostgreSQL, if it fails partway, all changes of that run are rolled back; fix the migration file and run it again. This also applies to the first `migrate`. MySQL commits after every DDL statement, so in the migration that failed, the tables created or altered before the error have already taken effect, while data changes made after the last DDL statement are rolled back. If the error is in its first statement, the tables of the migration before it may already be changed while its version was not recorded. The error message includes a note about this: compare with the tables and data in the database first, revert them by hand, and then run it again. Back up, review, and verify formal changes against the relevant database. One SQLite example does not replace MySQL/PostgreSQL deployment acceptance testing.

Do not run two `migrate` commands on the same database at the same time. When you deploy to several machines, run `migrate` on only one of them. If two runs overlap, the run that arrives second reports an error. On SQLite and PostgreSQL, that second run leaves no changes behind. On MySQL, data changes that the second run made before the error may already have taken effect: when a migration changes data first and then creates a table, the data is changed twice.

## Differences between databases

The framework's tests run generation, migration, renames, adoption, recovery, and downgrades on SQLite and MySQL 8.0. PostgreSQL is not part of routine testing; MariaDB has not been tested.

A migration file is written against the database that generated it: column types can use that database's own forms (for example `mysql.VARCHAR(...)` or `postgresql.JSONB(...)`, with the corresponding import in the file). Develop and deploy on the same kind of database; do not generate on SQLite and execute on MySQL.

On SQLite, while `migrate` or `downgrade` runs, it holds write access to the database file: other connections that want to write have to wait, and report database is locked if they wait too long. The other way round, while a service is writing, the migration also waits, by default for at most 5 seconds. The whole run is in one transaction, so running `VACUUM` or `BEGIN` in a migration raises an error. Switching `PRAGMA journal_mode` either raises an error, or raises no error but does not take effect; do it outside migrations. Also do not write `COMMIT`: if something fails later, the changes before it cannot be rolled back. Foreign key checks are always off during a migration, even if the project has turned them on for its connections: `ON DELETE CASCADE` does not run, so when you delete rows from a parent table, delete the child rows yourself.

PostgreSQL rewrites the CHECK constraints it stores (for example, `kind != 'a'` reads back as `kind::text <> 'a'::text`), and the framework compares them only as text there: adopting an existing table is rejected, and a table rename goes unrecognized, so you are asked whether to delete the old table instead. When this happens, change the CHECK in the model to the form the database reports.

MySQL needs additional care:

- Every DDL statement commits immediately, so a revision cannot be rolled back as a whole. After a failure partway through, the earlier statements have already taken effect but the version number has not been updated. First use `SHOW CREATE TABLE` to see how far it got, undo or complete the changes by hand, then run again.
- An index that a foreign key is using cannot be dropped on its own (error 1553). A generated migration removes the foreign key first, swaps the index, then adds the foreign key back; MySQL checks the data of the whole table when adding it back, which takes a while on a large table. A handwritten operation must follow the same order, or create the new index before dropping the old one.
- MySQL rewrites the definitions it stores: `true` reads back as `1`, `0` in a decimal column reads back as `0.00`, and `NOT (a > 3)` in a CHECK reads back as `a <= 3`. When generating a migration, detecting a rename, or adopting an existing table, the framework creates a temporary table from the model (`CREATE TEMPORARY TABLE`, visible only to the current connection and dropped after use), reads it back, and compares against that, so these rewrites produce no extra migrations. The account that runs `makemigrations` and `migrate` needs the `CREATE TEMPORARY TABLES` privilege.

<!-- source: zh/developers/migrations.md @ b5c1e09b -->
