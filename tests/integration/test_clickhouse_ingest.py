"""Run the ingest contract against a real ClickHouse HTTP endpoint."""

import gzip
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import clickhouse_connect
import pytest
from clickhouse_connect.driver.exceptions import OperationalError
from pts_platform.ingest import BatchKey, IngestError, IngestScope, TelemetryIngest
from pts_platform.metrics import MetricBatch, MetricPoint, Recorder
from pts_platform.metrics.contract import MAX_UINT64
from pts_platform.runner_spool import RunnerSpool

START = datetime(2026, 1, 1, tzinfo=UTC)
SCOPE = IngestScope(project_id="p", run_id=r"run\t1", workload_id="w")


@pytest.fixture
def client():
    dsn = os.getenv("PTS_TEST_CLICKHOUSE_DSN")
    if not dsn:
        pytest.skip("PTS_TEST_CLICKHOUSE_DSN is required for ClickHouse integration")
    with isolated_clickhouse(dsn) as connection:
        yield connection


@contextmanager
def isolated_clickhouse(dsn):
    with clickhouse_connect.get_client(dsn=dsn, send_receive_timeout=15) as admin:
        database = f"ingest_{uuid4().hex}"
        admin.command(f"CREATE DATABASE {database}")
        try:
            with clickhouse_connect.get_client(
                dsn=dsn, database=database, send_receive_timeout=15, autogenerate_session_id=False
            ) as connection:
                TelemetryIngest(connection).initialize()
                yield connection
        finally:
            admin.command(f"DROP DATABASE {database} SYNC")


def batch(seq=1, *, shard="s1", project="p", run=SCOPE.run_id, workload="w", sent=2):
    time = START + timedelta(seconds=seq)
    return MetricBatch(
        project_id=project,
        run_id=run,
        workload_id=workload,
        shard_id=shard,
        attempt=1,
        sequence=seq,
        watermark=time,
        points=(MetricPoint(ts=time, operation="checkout", sent=sent),) if sent else (),
    )


def wire(*batches):
    return json.dumps([item.model_dump(mode="json") for item in batches]).encode()


def test_sync_ack_and_logical_dedup_across_connections(client):
    ingest = TelemetryIngest(client)
    ingest.initialize()
    metrics = batch()
    first = ingest.accept(SCOPE, gzip.compress(wire(metrics)), encoding="gzip")
    assert first[0].model_dump() == {
        **SCOPE.model_dump(),
        "shard_id": "s1",
        "attempt": 1,
        "sequence": 1,
    }
    assert ingest.accept(SCOPE, wire(metrics, metrics)) == first
    assert client.query("SELECT count() FROM perf_metric_batches").first_row == (2,)
    with clickhouse_connect.get_client(
        dsn=os.environ["PTS_TEST_CLICKHOUSE_DSN"], database=client.database
    ) as reader:
        report = TelemetryIngest(reader).report(SCOPE)
    assert (report.sent, report.watermark, report.incomplete) == (2, metrics.watermark, False)


def test_lost_write_confirmation_allows_retransmission(client, monkeypatch):
    ingest = TelemetryIngest(client)
    real_insert = client.insert

    def insert_then_disconnect(*args, **kwargs):
        real_insert(*args, **kwargs)
        raise OperationalError("connection lost after write")

    with monkeypatch.context() as changes:
        changes.setattr(client, "insert", insert_then_disconnect)
        with pytest.raises(OperationalError):
            ingest.accept(SCOPE, wire(batch()))
    assert ingest.accept(SCOPE, wire(batch()))[0].sequence == 1
    assert ingest.report(SCOPE).sent == 2


def test_rejected_insert_does_not_ack(client):
    ingest = TelemetryIngest(client)
    client.command("ALTER TABLE perf_metric_batches ADD CONSTRAINT reject_test CHECK sequence != 1")
    with pytest.raises(clickhouse_connect.driver.exceptions.DatabaseError):
        ingest.accept(SCOPE, wire(batch(2), batch()))
    assert client.query("SELECT count() FROM perf_metric_batches").first_row == (0,)


def test_watermark_gap_expected_producers_and_scope(client):
    ingest = TelemetryIngest(client)
    seq_two = batch(2)
    ingest.accept(SCOPE, wire(seq_two))
    assert ingest.report(SCOPE).incomplete
    ingest.accept(SCOPE, wire(batch(), batch(shard="s2", sent=0)))
    ingest.accept(
        SCOPE.model_copy(update={"project_id": "other"}),
        wire(batch(project="other", sent=100)),
    )
    ingest.accept(
        SCOPE.model_copy(update={"workload_id": "w2"}),
        wire(batch(workload="w2", sent=100)),
    )
    ingest.accept(
        SCOPE.model_copy(update={"run_id": SCOPE.run_id + "2"}),
        wire(batch(run=SCOPE.run_id + "2", sent=100)),
    )
    expected = {("s1", 1), ("s2", 1)}
    report = ingest.report(SCOPE, expected_producers=expected)
    assert report.sent == 4
    assert report.watermark == batch().watermark
    assert not report.incomplete
    assert ingest.report(SCOPE, expected_producers=expected | {("s3", 1)}).incomplete
    incomplete = batch(3).model_copy(update={"incomplete": True})
    ingest.accept(SCOPE, wire(incomplete))
    assert ingest.report(SCOPE, expected_producers=expected).incomplete


def test_conflict_rejected_before_insert_or_raised_during_read(client):
    ingest = TelemetryIngest(client)
    original, changed = batch(), batch(sent=4)
    with pytest.raises(IngestError, match="METRIC_BATCH_CONFLICT"):
        ingest.accept(SCOPE, wire(original, changed))
    assert ingest.report(SCOPE).watermark is None
    ingest.accept(SCOPE, wire(original))
    ingest.accept(SCOPE, wire(changed))
    client.command("OPTIMIZE TABLE perf_metric_batches FINAL")
    with pytest.raises(IngestError, match="METRIC_BATCH_CONFLICT"):
        ingest.report(SCOPE)


def test_concurrent_retransmissions_from_independent_clients(client):
    dsn, database = os.environ["PTS_TEST_CLICKHOUSE_DSN"], client.database
    payload = wire(batch(2), batch())

    def send(_):
        with clickhouse_connect.get_client(dsn=dsn, database=database) as connection:
            return TelemetryIngest(connection).accept(SCOPE, payload)

    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(send, range(4)))
    assert all(ack == receipts[0] for ack in receipts)
    assert client.query("SELECT count() FROM perf_metric_batches").first_row == (8,)
    assert TelemetryIngest(client).report(SCOPE).sent == 4


def test_report_deduplicates_before_applying_row_limit(client, monkeypatch):
    monkeypatch.setattr("pts_platform.ingest.MAX_REPORT_BATCHES", 2)
    ingest = TelemetryIngest(client)
    upload = wire(batch(), batch(2))
    ingest.accept(SCOPE, upload)
    ingest.accept(SCOPE, upload)
    assert ingest.report(SCOPE).sent == 4
    ingest.accept(SCOPE, wire(batch(3)))
    with pytest.raises(IngestError, match="INGEST_REPORT_TOO_LARGE"):
        ingest.report(SCOPE)


def test_histogram_and_uint64_counters_survive_storage(client):
    recorder = Recorder(**SCOPE.model_dump(), shard_id="s1", attempt=1)
    recorder.record_completed(START, "checkout", "success", 100, bytes_sent=MAX_UINT64)
    recorder.record_completed(START, "checkout", "timeout", 400)
    metrics = recorder.flush_before(START + timedelta(seconds=1))
    ingest = TelemetryIngest(client)
    ingest.accept(SCOPE, wire(metrics))
    ingest.accept(SCOPE, wire(metrics))
    report = ingest.report(SCOPE)

    assert (report.completed, report.failed, report.timeout) == (2, 1, 1)
    assert report.art_us == 250
    assert report.quantile(0.95) == (250, 500)
    assert report.bytes_sent == MAX_UINT64


def test_runner_replays_after_lost_ack_without_double_counting(client, tmp_path):
    ingest = TelemetryIngest(client)
    path = tmp_path / "runner.sqlite3"
    spool = RunnerSpool(path)
    spool.enqueue(batch())
    spool.enqueue(batch(2))

    def accept_then_disconnect(scope, payload, *, encoding):
        assert ingest.accept(scope, payload, encoding=encoding) == (
            BatchKey.from_batch(batch()),
            BatchKey.from_batch(batch(2)),
        )
        raise OperationalError("runner lost ACK")

    with pytest.raises(OperationalError, match="runner lost ACK"):
        spool.upload_once(accept_then_disconnect)

    restarted = RunnerSpool(path)
    assert restarted.upload_once(ingest.accept) == (
        BatchKey.from_batch(batch()),
        BatchKey.from_batch(batch(2)),
    )
    assert restarted.upload_once(ingest.accept) == ()
    assert client.query("SELECT count() FROM perf_metric_batches").first_row == (4,)
    report = ingest.report(SCOPE)
    assert (report.sent, report.watermark, report.incomplete) == (4, batch(2).watermark, False)
