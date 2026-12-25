"""Test-owned mysqld processes for the checks that need a real MySQL server."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping
from functools import cache
from pathlib import Path
from urllib.parse import quote

import pymysql

MINIMUM_MYSQL_VERSION = (8, 0)


def require_mysql_server(
    resolver: Callable[[str], str | None] = shutil.which,
    environ: Mapping[str, str] = os.environ,
) -> str:
    """The mysqld the migration checks run: ``$MYSQL_SERVER``, else the one on PATH.

    没有、太旧或其实是 MariaDB 时让门禁失败，不跳过：迁移在 SQLite 上全绿，不代表在 MySQL 上能用。
    """
    executable = environ.get("MYSQL_SERVER") or resolver("mysqld")
    if executable is None:
        raise RuntimeError("mysqld is required for the Linux integration gate; set MYSQL_SERVER or put it on PATH")
    version = mysql_server_version(executable)
    if version < MINIMUM_MYSQL_VERSION:
        found = ".".join(map(str, version))
        needed = ".".join(map(str, MINIMUM_MYSQL_VERSION))
        raise RuntimeError(f"mysqld {found} at {executable} is older than {needed}; set MYSQL_SERVER to a newer one")
    return executable


@cache
def mysql_server_version(executable: str) -> tuple[int, int]:
    """The major and minor version ``mysqld --version`` reports."""
    output = subprocess.run([executable, "--no-defaults", "--version"], capture_output=True, text=True, check=True, timeout=10).stdout
    match = re.search(r"Ver (\d+)\.(\d+)", output)
    if match is None or "mariadb" in output.casefold():
        raise RuntimeError(f"{executable} is not an Oracle MySQL server: {output!r}")
    return int(match[1]), int(match[2])


class MySQLProcess:
    """Own one empty mysqld that listens only on a temporary Unix socket."""

    def __init__(self, executable: str) -> None:
        # The packaged AppArmor profile lets mysqld write to /tmp and /var/tmp only.
        self._directory = tempfile.TemporaryDirectory(prefix="oldman-mysql-")
        root = Path(self._directory.name)
        self.socket_path = root / "mysql.sock"
        self._log_path = root / "mysql.log"
        base = [executable, "--no-defaults", f"--datadir={root / 'data'}", f"--log-error={self._log_path}"]
        try:
            subprocess.run([*base, "--initialize-insecure"], check=True, timeout=120, capture_output=True)
        except subprocess.SubprocessError as error:
            log = self._log()
            self._directory.cleanup()
            raise RuntimeError(f"mysqld could not create its data directory: {log}") from error
        self.process = subprocess.Popen(
            [
                *base,
                f"--socket={self.socket_path}",
                f"--pid-file={root / 'mysql.pid'}",
                "--skip-networking",
                "--mysqlx=OFF",
                "--skip-log-bin",
                "--innodb-flush-log-at-trx-commit=0",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 60
        while self.process.poll() is None and time.monotonic() < deadline:
            try:
                self._connect().close()
                return
            except pymysql.err.OperationalError:
                time.sleep(0.1)
        log = self._log()
        self.stop()
        raise RuntimeError(f"mysqld did not start: {log}")

    def _log(self) -> str:
        """The end of the server's own log, for a failure message."""
        return self._log_path.read_text(encoding="utf-8", errors="replace")[-2000:] if self._log_path.exists() else "no log"

    def _connect(self, database: str | None = None) -> pymysql.connections.Connection:
        """Open one connection as the passwordless root of this private server."""
        return pymysql.connect(unix_socket=str(self.socket_path), user="root", database=database, autocommit=True)

    def create_database(self) -> str:
        """Create one empty database and return its name."""
        name = f"oldman_{uuid.uuid4().hex[:16]}"
        self.query(None, f"CREATE DATABASE {name}")
        return name

    def query(self, database: str | None, statement: str) -> list[tuple[object, ...]]:
        """Run one statement and return its rows."""
        connection = self._connect(database)
        try:
            with connection.cursor() as cursor:
                cursor.execute(statement)
                return list(cursor.fetchall())
        finally:
            connection.close()

    def url(self, database: str) -> str:
        """The async SQLAlchemy URL of one database, the form a project puts in database.url."""
        return f"mysql+aiomysql://root@localhost/{database}?unix_socket={quote(str(self.socket_path), safe='')}"

    def stop(self) -> None:
        """Stop mysqld if it is still running and delete its data."""
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10)
        self._directory.cleanup()
