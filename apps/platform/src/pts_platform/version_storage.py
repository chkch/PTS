"""Shared immutable version rows for the control plane's asset stores."""

import sqlite3
from contextlib import closing, nullcontext
from enum import Enum
from pathlib import Path
from typing import Protocol

import psycopg
from psycopg import IsolationLevel
from psycopg.rows import DictRow, tuple_row

type VersionKey = tuple[str, str, str]
type VersionRow = tuple[str, bytes]


class VersionTable(Enum):
    # All SQL identifiers come from these fixed layouts, never from an asset key.
    DATASET = ("dataset_versions", "parameter_dataset_versions", "dataset_id", "metadata")
    HTTP_DRAFT = ("http_draft_versions", "http_draft_versions", "request_id", "content_sha256")
    HTTP_PUBLICATION = (
        "http_api_publications",
        "http_api_publications",
        "request_id",
        "content_sha256",
    )
    HTTP_SCENARIO_DRAFT = (
        "http_scenario_draft_versions",
        "http_scenario_draft_versions",
        "scenario_id",
        "content_sha256",
    )


class VersionRows(Protocol):
    def insert(self, key: VersionKey, row: VersionRow) -> VersionRow | None:
        """Insert a row atomically, or return the committed row that owns the key."""

    def select(self, key: VersionKey, include_content: bool = True) -> VersionRow | None:
        """Read the version by its full project-scoped key."""


class SQLiteVersionRows:
    def __init__(self, path: Path, layout: VersionTable):
        self._path = path
        self._table, _, self._asset, self._metadata = layout.value
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute(f"""
                CREATE TABLE IF NOT EXISTS {self._table} (
                    project_id TEXT NOT NULL,
                    {self._asset} TEXT NOT NULL,
                    version TEXT NOT NULL,
                    {self._metadata} TEXT NOT NULL,
                    content BLOB NOT NULL,
                    PRIMARY KEY (project_id, {self._asset}, version)
                )
            """)

    def insert(self, key: VersionKey, row: VersionRow) -> VersionRow | None:
        with closing(sqlite3.connect(self._path)) as db, db:
            cursor = db.execute(
                f"INSERT INTO {self._table} "
                f"(project_id, {self._asset}, version, {self._metadata}, content) "
                f"VALUES (?, ?, ?, ?, ?) ON CONFLICT (project_id, {self._asset}, version) "
                "DO NOTHING",
                (*key, *row),
            )
            if cursor.rowcount == 0:
                return db.execute(
                    f"SELECT {self._metadata}, content FROM {self._table} "
                    f"WHERE project_id = ? AND {self._asset} = ? AND version = ?",
                    key,
                ).fetchone()
        return None

    def select(self, key: VersionKey, include_content: bool = True) -> VersionRow | None:
        with closing(sqlite3.connect(self._path)) as db, db:
            return db.execute(
                f"SELECT {self._metadata}, CASE WHEN ? THEN content ELSE X'' END "
                f"FROM {self._table} WHERE project_id = ? AND {self._asset} = ? AND version = ?",
                (include_content, *key),
            ).fetchone()


class PostgresVersionRows:
    def __init__(
        self,
        dsn: str,
        layout: VersionTable,
        *,
        read_connection: psycopg.Connection[DictRow] | None = None,
    ):
        self._dsn = dsn
        _, self._table, self._asset, self._metadata = layout.value
        self._read_connection = read_connection

    def insert(self, key: VersionKey, row: VersionRow) -> VersionRow | None:
        with psycopg.connect(self._dsn) as db:
            # After INSERT waits for a concurrent writer, SELECT must see the committed row.
            db.isolation_level = IsolationLevel.READ_COMMITTED
            cursor = db.execute(
                f"INSERT INTO {self._table} "
                f"(project_id, {self._asset}, version, {self._metadata}, content) "
                f"VALUES (%s, %s, %s, %s, %s) ON CONFLICT (project_id, {self._asset}, version) "
                "DO NOTHING",
                (*key, *row),
            )
            if cursor.rowcount == 0:
                return db.execute(
                    f"SELECT {self._metadata}, content FROM {self._table} "
                    f"WHERE project_id = %s AND {self._asset} = %s AND version = %s",
                    key,
                ).fetchone()
        return None

    def select(self, key: VersionKey, include_content: bool = True) -> VersionRow | None:
        # Reservation reads through the caller's transaction.
        context = (
            nullcontext(self._read_connection)
            if self._read_connection is not None
            else psycopg.connect(self._dsn)
        )
        with context as db, db.cursor(row_factory=tuple_row) as cursor:
            return cursor.execute(
                f"SELECT {self._metadata}, CASE WHEN %s THEN content ELSE ''::bytea END "
                f"FROM {self._table} WHERE project_id = %s AND {self._asset} = %s AND version = %s",
                (include_content, *key),
            ).fetchone()
