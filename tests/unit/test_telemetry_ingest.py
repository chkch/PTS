import gzip
from unittest.mock import Mock

import pytest
from clickhouse_connect.driver.client import Client
from pts_platform.ingest import IngestError, IngestScope, TelemetryIngest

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
