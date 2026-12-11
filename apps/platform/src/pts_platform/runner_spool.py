"""Runner-side durable metric uploads using the S005-D ACK contract."""

import gzip
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Protocol

from .ingest import MAX_UPLOAD_BATCHES, MAX_UPLOAD_BYTES, BatchKey, IngestScope
from .metrics import MetricBatch

_CREATE = """
CREATE TABLE IF NOT EXISTS pending_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_key TEXT NOT NULL UNIQUE,
    scope TEXT NOT NULL,
    payload BLOB NOT NULL
)
"""


class SpoolError(ValueError):
    """The queue refused a batch or received an invalid acknowledgement."""


class Upload(Protocol):
    def __call__(
        self, scope: IngestScope, payload: bytes, /, *, encoding: str
    ) -> tuple[BatchKey, ...]: ...


class RunnerSpool:
    """Use one SQLite file in the Runner's private local spool directory."""

    def __init__(self, path: Path, *, max_batches: int = 4096, max_bytes: int = 64 * 1024 * 1024):
        if any(type(limit) is not int or limit <= 0 for limit in (max_batches, max_bytes)):
            raise ValueError("SPOOL_LIMIT_INVALID")
        self._path = path
        self._max_batches = max_batches
        self._max_bytes = max_bytes
        with closing(self._connect()) as db, db:
            db.execute(_CREATE)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._path, isolation_level="IMMEDIATE")
        try:
            db.execute("PRAGMA synchronous = FULL")
        except sqlite3.Error:
            db.close()
            raise
        return db

    def enqueue(self, batch: MetricBatch) -> None:
        """Persist a sealed batch before reporting that it has been queued."""
        payload = batch.model_dump_json().encode()
        if len(payload) + 2 > MAX_UPLOAD_BYTES:
            raise SpoolError("SPOOL_BATCH_TOO_LARGE")
        key = BatchKey.from_batch(batch).model_dump_json()
        scope = IngestScope(
            project_id=batch.project_id, run_id=batch.run_id, workload_id=batch.workload_id
        ).model_dump_json()

        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT payload FROM pending_batches WHERE batch_key = ?", (key,)
            ).fetchone()
            if existing is not None:
                if existing[0] != payload:
                    raise SpoolError("METRIC_BATCH_CONFLICT")
                return
            count, used_bytes = db.execute(
                "SELECT count(*), coalesce(sum(length(payload)), 0) FROM pending_batches"
            ).fetchone()
            if count >= self._max_batches or used_bytes + len(payload) > self._max_bytes:
                raise SpoolError("SPOOL_FULL")
            db.execute(
                "INSERT INTO pending_batches (batch_key, scope, payload) VALUES (?, ?, ?)",
                (key, scope, payload),
            )

    def upload_once(self, upload: Upload) -> tuple[BatchKey, ...]:
        """Attempt the oldest pending group and remove only valid acknowledged rows."""
        rows = self._next_upload()
        if not rows:
            return ()
        scope = IngestScope.model_validate_json(rows[0][2])
        sent = {BatchKey.model_validate_json(key): row_id for row_id, key, _, _ in rows}
        payload = b"[" + b",".join(row[3] for row in rows) + b"]"
        compressed = gzip.compress(payload, mtime=0)
        if len(compressed) <= MAX_UPLOAD_BYTES:
            ack = upload(scope, compressed, encoding="gzip")
        else:
            ack = upload(scope, payload, encoding="identity")

        if (
            not isinstance(ack, tuple)
            or len(ack) > len(sent)
            or any(not isinstance(key, BatchKey) or key not in sent for key in ack)
            or len(set(ack)) != len(ack)
        ):
            raise SpoolError("SPOOL_ACK_INVALID")
        if ack:
            with closing(self._connect()) as db, db:
                db.executemany(
                    "DELETE FROM pending_batches WHERE id = ?", ((sent[key],) for key in ack)
                )
        return ack

    def _next_upload(self) -> list[tuple[int, str, str, bytes]]:
        rows = []
        body_size = 2
        with closing(self._connect()) as db:
            for row in db.execute(
                "SELECT id, batch_key, scope, payload FROM pending_batches ORDER BY id LIMIT ?",
                (MAX_UPLOAD_BATCHES,),
            ):
                if rows and row[2] != rows[0][2]:
                    break
                body_size += len(row[3]) + bool(rows)
                if body_size > MAX_UPLOAD_BYTES:
                    break
                rows.append(row)
        return rows
