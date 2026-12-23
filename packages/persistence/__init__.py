"""PostgreSQL persistence: connection pool and SQL migrations."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

Row = dict[str, Any]
MIGRATION_LOCK_KEY = 0x45414950_0001


class Database:
    """A pooled connection source. One instance per process."""

    def __init__(self, dsn: str, *, min_size: int = 1, max_size: int = 10) -> None:
        self._pool: ConnectionPool[Connection[Row]] = ConnectionPool(
            dsn,
            min_size=min_size,
            max_size=max_size,
            open=False,
            kwargs={"row_factory": dict_row, "autocommit": True, "prepare_threshold": None},
        )
        self._pool.open(wait=True, timeout=30)

    @property
    def pool(self) -> ConnectionPool[Connection[Row]]:
        return self._pool

    @contextmanager
    def connection(self) -> Iterator[Connection[Row]]:
        with self._pool.connection() as conn:
            yield conn

    @contextmanager
    def transaction(self) -> Iterator[Connection[Row]]:
        with self._pool.connection() as conn, conn.transaction():
            yield conn

    def ping(self) -> bool:
        with self.connection() as conn:
            return conn.execute("SELECT 1 AS ok").fetchone() == {"ok": 1}

    def close(self) -> None:
        self._pool.close()


class MigrationError(Exception):
    pass


def apply_migrations(db: Database, directory: Path, *, table: str = "schema_migrations") -> list[str]:
    """Apply ``NNNN_name.sql`` files in order, once each.

    A checksum is stored with every applied file. Editing a file after it has
    been applied is an error: schema changes go in a new migration.
    """
    if not table.isidentifier():
        raise ValueError("invalid migration table name")
    applied_now: list[str] = []
    with db.transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_KEY,))
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {table} ("
            "name text PRIMARY KEY, checksum text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        known = {
            row["name"]: row["checksum"]
            for row in conn.execute(f"SELECT name, checksum FROM {table}")  # noqa: S608
        }
        for path in sorted(directory.glob("*.sql")):
            sql = path.read_text(encoding="utf-8")
            checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
            if path.name in known:
                if known[path.name] != checksum:
                    raise MigrationError(f"{path.name} changed after it was applied")
                continue
            conn.execute(sql)
            conn.execute(
                f"INSERT INTO {table} (name, checksum) VALUES (%s, %s)",  # noqa: S608
                (path.name, checksum),
            )
            applied_now.append(path.name)
    return applied_now
