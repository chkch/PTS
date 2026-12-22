import gzip
import json
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from clickhouse_connect.driver.client import Client
from pts_platform.ingest import BatchKey, IngestError, IngestScope, TelemetryIngest
from pts_platform.metrics import BUCKET_COUNTS, MetricBatch, MetricPoint, Recorder

SCOPE = IngestScope(project_id="p", run_id="r", workload_id="w")
HEARTBEAT = b"""{
    "project_id":"p","run_id":"r","workload_id":"w","shard_id":"s",
    "attempt":1,"sequence":1,"watermark":"2026-01-01T00:00:00Z"
}"""
ENCODED = b"[" + HEARTBEAT + b"]"


@pytest.mark.parametrize(
    ("payload", "encoding", "error"),
    [
        (b"[]", "identity", "INGEST_BATCH_INVALID"),
        (b"[{", "identity", "INGEST_BATCH_INVALID"),
        (ENCODED.replace(b'"sequence":1', b'"sequence":true'), "identity", "INGEST_BATCH_INVALID"),
        (b"[" + b",".join([HEARTBEAT] * 65) + b"]", "identity", "INGEST_BATCH_INVALID"),
        (ENCODED, "br", "INGEST_ENCODING_UNSUPPORTED"),
        (b"broken", "gzip", "INGEST_BATCH_INVALID"),
        (gzip.compress(ENCODED)[:-1], "gzip", "INGEST_BATCH_INVALID"),
        (b" " * (4 * 1024 * 1024 + 1), "identity", "INGEST_PAYLOAD_TOO_LARGE"),
        (gzip.compress(b" " * (4 * 1024 * 1024 + 1)), "gzip", "INGEST_PAYLOAD_TOO_LARGE"),
        (
            ENCODED.replace(b'"project_id":"p"', b'"project_id":"other"'),
            "identity",
            "METRIC_SCOPE_MISMATCH",
        ),
    ],
)
def test_invalid_upload_never_writes(payload, encoding, error):
    client = Mock(spec=Client)
    with pytest.raises(IngestError, match=error):
        TelemetryIngest(client).accept(SCOPE, payload, encoding=encoding)
    client.insert.assert_not_called()


def test_report_throws_on_logical_row_limit(monkeypatch):
    monkeypatch.setattr("pts_platform.ingest.MAX_REPORT_BATCHES", 1)
    client = Mock(spec=Client)
    client.query.return_value.result_rows = [(HEARTBEAT.decode(), 0), (HEARTBEAT.decode(), 0)]
    with pytest.raises(IngestError, match="INGEST_REPORT_TOO_LARGE"):
        TelemetryIngest(client).report(SCOPE)


def test_report_throws_on_payload_byte_limit(monkeypatch):
    monkeypatch.setattr("pts_platform.ingest.MAX_REPORT_BYTES", 1)
    client = Mock(spec=Client)
    client.query.return_value.result_rows = [(HEARTBEAT.decode(), 0)]
    with pytest.raises(IngestError, match="INGEST_REPORT_TOO_LARGE"):
        TelemetryIngest(client).report(SCOPE)


def recorded(schema, thresholds=(), shard="s"):
    """One stored batch in the given schema, holding one 400 µs completion."""
    if schema == 2:
        recorder = Recorder(
            **SCOPE.model_dump(), shard_id=shard, attempt=1, slo_thresholds_us=thresholds
        )
        recorder.record_completed(datetime(2026, 1, 1, tzinfo=UTC), "checkout", "success", 400)
        return recorder.flush_before(datetime(2026, 1, 1, 0, 0, 1, tzinfo=UTC))
    buckets = [0] * BUCKET_COUNTS[1]
    buckets[3] = 1
    return MetricBatch(
        **SCOPE.model_dump(),
        shard_id=shard,
        attempt=1,
        sequence=1,
        watermark=datetime(2026, 1, 1, tzinfo=UTC),
        points=(
            MetricPoint(
                ts=datetime(2026, 1, 1, tzinfo=UTC),
                operation="checkout",
                status_class="success",
                completed=1,
                success=1,
                duration_sum_us=400,
                duration_count=1,
                bucket_counts=tuple(buckets),
            ),
        ),
    )


def upload(batch):
    return b"[" + batch.model_dump_json().encode() + b"]"


def test_retry_of_pre_v2_upload_keeps_original_canonical_bytes():
    # ClickHouse compares payload strings, even for semantically identical retries.
    legacy = recorded(1).model_dump(mode="json")
    legacy.pop("slo_thresholds_us", None)
    legacy["points"][0].pop("slo_counts", None)
    raw = json.dumps(legacy, separators=(",", ":"))
    client = Mock(spec=Client)
    TelemetryIngest(client).accept(SCOPE, f"[{raw}]".encode())
    args, kwargs = client.insert.call_args
    assert args[1][0][kwargs["column_names"].index("payload")] == raw


def test_schema_v2_upload_is_acknowledged_with_slo_counts_and_bad_shapes_never_write():
    client = Mock(spec=Client)
    batch = recorded(2, (1000,))
    assert TelemetryIngest(client).accept(SCOPE, upload(batch)) == (
        BatchKey(**SCOPE.model_dump(), shard_id="s", attempt=1, sequence=1),
    )
    args, kwargs = client.insert.call_args
    stored = json.loads(args[1][0][kwargs["column_names"].index("payload")])
    point = stored["points"][0]
    assert (stored["sequence"], point["histogram_schema"], point["slo_counts"]) == (1, 2, [1])

    client.reset_mock()
    v1_shaped = point | {"bucket_counts": [0] * BUCKET_COUNTS[1]}
    impossible_count = point | {"slo_counts": [2]}
    for bad in (v1_shaped, impossible_count):
        payload = b"[" + json.dumps(stored | {"points": [bad]}).encode() + b"]"
        with pytest.raises(IngestError, match="INGEST_BATCH_INVALID"):
            TelemetryIngest(client).accept(SCOPE, payload)
    client.insert.assert_not_called()


def test_report_refuses_to_merge_v1_and_v2_batches():
    client = Mock(spec=Client)
    client.query.return_value.result_rows = [
        (recorded(1).model_dump_json(), 0),
        (recorded(2, shard="t").model_dump_json(), 0),
    ]
    with pytest.raises(ValueError, match="METRIC_SCHEMA_MIXED"):
        TelemetryIngest(client).report(SCOPE)
    client.query.return_value.result_rows = [(recorded(2, (1000,)).model_dump_json(), 0)]
    report = TelemetryIngest(client).report(SCOPE)
    assert (report.histogram_schema, report.slo_counts) == (2, (1,))
    assert report.quantile(0.95) == (393, 412)
