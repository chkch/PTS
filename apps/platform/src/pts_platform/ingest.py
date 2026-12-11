"""Bounded, synchronous ClickHouse ingest for authorized metric uploads."""

import gzip
import zlib
from collections.abc import Callable
from io import BytesIO
from typing import Annotated

from clickhouse_connect.driver.client import Client
from pydantic import Field, TypeAdapter, ValidationError

from .metrics import Aggregate, MetricBatch, aggregate
from .metrics.contract import ID, Attempt, Contract, Sequence

MAX_UPLOAD_BYTES = 4 * 1024 * 1024
MAX_UPLOAD_BATCHES = 64
MAX_REPORT_BYTES = 32 * 1024 * 1024
MAX_REPORT_BATCHES = 1024

_UPLOAD = TypeAdapter(
    Annotated[tuple[MetricBatch, ...], Field(min_length=1, max_length=MAX_UPLOAD_BATCHES)]
)

_CREATE = """
CREATE TABLE IF NOT EXISTS perf_metric_batches (
    project_id String,
    run_id String,
    workload_id String,
    shard_id String,
    attempt UInt32,
    sequence UInt64,
    payload String,
    received_at DateTime('UTC') DEFAULT now()
) ENGINE = MergeTree
PARTITION BY toYYYYMM(received_at)
ORDER BY (project_id, run_id, workload_id, shard_id, attempt, sequence)
TTL received_at + INTERVAL 90 DAY DELETE
"""

_REPORT = """
SELECT min(payload) AS batch_payload, min(payload) != max(payload) AS conflicted
FROM perf_metric_batches
WHERE project_id = {project_id:String}
  AND run_id = {run_id:String}
  AND workload_id = {workload_id:String}
GROUP BY shard_id, attempt, sequence
LIMIT {row_limit:UInt32}
"""

_KEY_COLUMNS = ("project_id", "run_id", "workload_id", "shard_id", "attempt", "sequence")


class IngestError(ValueError):
    """A payload or report contract error."""


class IngestScope(Contract):
    project_id: ID
    run_id: ID
    workload_id: ID

    def contains(self, batch: MetricBatch) -> bool:
        return (self.project_id, self.run_id, self.workload_id) == (
            batch.project_id,
            batch.run_id,
            batch.workload_id,
        )


class BatchKey(IngestScope):
    shard_id: ID
    attempt: Attempt
    sequence: Sequence

    @classmethod
    def from_batch(cls, batch: MetricBatch) -> "BatchKey":
        return cls(**{column: getattr(batch, column) for column in _KEY_COLUMNS})


def _decode(payload: bytes, encoding: str) -> tuple[MetricBatch, ...]:
    if len(payload) > MAX_UPLOAD_BYTES:
        raise IngestError("INGEST_PAYLOAD_TOO_LARGE")
    if encoding == "gzip":
        try:
            with gzip.GzipFile(fileobj=BytesIO(payload)) as stream:
                payload = stream.read(MAX_UPLOAD_BYTES + 1)
        except (OSError, EOFError, zlib.error) as error:
            raise IngestError("INGEST_BATCH_INVALID") from error
        if len(payload) > MAX_UPLOAD_BYTES:
            raise IngestError("INGEST_PAYLOAD_TOO_LARGE")
    elif encoding != "identity":
        raise IngestError("INGEST_ENCODING_UNSUPPORTED")
    try:
        return _UPLOAD.validate_json(payload)
    except ValidationError as error:
        raise IngestError("INGEST_BATCH_INVALID") from error


class TelemetryIngest:
    """Use with a trusted scope and a ClickHouse client scoped to the ingest database."""

    def __init__(self, client: Client):
        self._client = client

    def initialize(self) -> None:
        """Create the batch ledger with the deployment's migration credentials."""
        self._client.command(_CREATE)

    def accept(
        self,
        scope: IngestScope,
        payload: bytes,
        *,
        encoding: str = "identity",
        authorize: Callable[[tuple[BatchKey, ...]], None] | None = None,
    ) -> tuple[BatchKey, ...]:
        unique: dict[BatchKey, str] = {}
        for batch in _decode(payload, encoding):
            if not scope.contains(batch):
                raise IngestError("METRIC_SCOPE_MISMATCH")
            key = BatchKey.from_batch(batch)
            canonical = batch.model_dump_json()
            if unique.setdefault(key, canonical) != canonical:
                raise IngestError("METRIC_BATCH_CONFLICT")
        keys = tuple(unique)
        if authorize is not None:
            authorize(keys)
        rows = [
            (*[getattr(key, column) for column in _KEY_COLUMNS], canonical)
            for key, canonical in unique.items()
        ]
        self._client.insert(
            "perf_metric_batches",
            rows,
            column_names=(*_KEY_COLUMNS, "payload"),
            settings={"async_insert": 0, "wait_end_of_query": 1},
        )
        return keys

    def report(
        self, scope: IngestScope, *, expected_producers: set[tuple[str, int]] | None = None
    ) -> Aggregate:
        row_limit = MAX_REPORT_BATCHES + 1
        rows = self._client.query(
            _REPORT,
            parameters={**scope.model_dump(), "row_limit": row_limit},
            settings={
                "max_rows_to_group_by": row_limit,
                "group_by_overflow_mode": "throw",
                "max_result_bytes": MAX_REPORT_BYTES,
                "result_overflow_mode": "throw",
                "max_memory_usage": 256 * 1024 * 1024,
                "max_execution_time": 15,
                "timeout_overflow_mode": "throw",
            },
        ).result_rows
        if len(rows) > MAX_REPORT_BATCHES:
            raise IngestError("INGEST_REPORT_TOO_LARGE")

        batches = []
        total_bytes = 0
        for payload, conflicted in rows:
            if conflicted:
                raise IngestError("METRIC_BATCH_CONFLICT")
            total_bytes += len(payload.encode())
            if total_bytes > MAX_REPORT_BYTES:
                raise IngestError("INGEST_REPORT_TOO_LARGE")
            batch = MetricBatch.model_validate_json(payload)
            if not scope.contains(batch):
                raise IngestError("METRIC_SCOPE_MISMATCH")
            batches.append(batch)
        return aggregate(batches, expected_producers=expected_producers)
