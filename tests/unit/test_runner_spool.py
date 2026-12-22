import gzip
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from pts_platform.ingest import BatchKey, IngestScope
from pts_platform.metrics import MetricBatch, Recorder
from pts_platform.runner_spool import RunnerSpool, SpoolError

SCOPE = IngestScope(project_id="p", run_id="r", workload_id="w")
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def batch(sequence=1, *, scope=SCOPE, incomplete=False):
    return MetricBatch(
        **scope.model_dump(),
        shard_id="s",
        attempt=1,
        sequence=sequence,
        watermark=NOW,
        incomplete=incomplete,
    )


def key(sequence=1, *, scope=SCOPE):
    return BatchKey(**scope.model_dump(), shard_id="s", attempt=1, sequence=sequence)


def unpack(body, encoding):
    return json.loads(gzip.decompress(body) if encoding == "gzip" else body)


def test_failed_upload_reopens_with_exact_original_payload(tmp_path):
    path = tmp_path / "runner.sqlite3"
    first = RunnerSpool(path)
    first.enqueue(batch())
    requests = []

    def disconnect(scope, body, *, encoding):
        requests.append((scope, body, encoding))
        raise OSError("lost response")

    with pytest.raises(OSError, match="lost response"):
        first.upload_once(disconnect)

    def accept(scope, body, *, encoding):
        assert (scope, body, encoding) == requests[0]
        assert encoding == "gzip"
        assert unpack(body, encoding) == [batch().model_dump(mode="json")]
        return (key(),)

    recovered = RunnerSpool(path)
    assert recovered.upload_once(accept) == (key(),)
    assert recovered.upload_once(disconnect) == ()


def test_partial_and_empty_ack_preserve_unconfirmed_batches(tmp_path):
    spool = RunnerSpool(tmp_path / "runner.sqlite3")
    for sequence in range(1, 4):
        spool.enqueue(batch(sequence))

    def partial(scope, body, *, encoding):
        assert scope == SCOPE
        assert [item["sequence"] for item in unpack(body, encoding)] == [1, 2, 3]
        return (key(2),)

    assert spool.upload_once(partial) == (key(2),)

    def unconfirmed(scope, body, *, encoding):
        assert [item["sequence"] for item in unpack(body, encoding)] == [1, 3]
        return ()

    assert spool.upload_once(unconfirmed) == ()
    assert spool.upload_once(unconfirmed) == ()


@pytest.mark.parametrize("bad_ack", [(key(), key(9)), (key(), key()), ({"sequence": 1},), None])
def test_invalid_ack_leaves_all_batches(tmp_path, bad_ack):
    spool = RunnerSpool(tmp_path / "runner.sqlite3")
    spool.enqueue(batch())
    with pytest.raises(SpoolError, match="SPOOL_ACK_INVALID"):
        spool.upload_once(lambda *args, **kwargs: bad_ack)
    assert spool.upload_once(lambda *args, **kwargs: (key(),)) == (key(),)


def test_count_and_byte_quotas_preserve_queued_data(tmp_path):
    quota = len(batch().model_dump_json().encode())
    for name, limits in [
        ("count", {"max_batches": 1}),
        ("bytes", {"max_bytes": quota}),
    ]:
        path = tmp_path / name
        spool = RunnerSpool(path, **limits)
        spool.enqueue(batch())
        spool = RunnerSpool(path, **limits)
        spool.enqueue(batch())
        with pytest.raises(SpoolError, match="METRIC_BATCH_CONFLICT"):
            spool.enqueue(batch(incomplete=True))
        with pytest.raises(SpoolError, match="SPOOL_FULL"):
            spool.enqueue(batch(2))
        assert spool.upload_once(lambda *args, **kwargs: (key(),)) == (key(),)
        spool.enqueue(batch(2))


def test_upload_groups_by_scope_and_never_exceeds_ingest_count(tmp_path):
    spool = RunnerSpool(tmp_path / "runner.sqlite3")
    other = SCOPE.model_copy(update={"workload_id": "w2"})
    for sequence in range(1, 66):
        spool.enqueue(batch(sequence))
    spool.enqueue(batch(scope=other))
    spool.enqueue(batch(66))

    def accept(scope, body, *, encoding):
        rows = unpack(body, encoding)
        assert all(item["workload_id"] == scope.workload_id for item in rows)
        return tuple(key(item["sequence"], scope=scope) for item in rows)

    assert spool.upload_once(accept) == tuple(key(i) for i in range(1, 65))
    assert spool.upload_once(accept) == (key(65),)
    assert spool.upload_once(accept) == (key(scope=other),)
    assert spool.upload_once(accept) == (key(66),)


def test_oversize_batch_and_request_splitting(tmp_path, monkeypatch):
    import pts_platform.runner_spool as runner_spool

    # Permit one batch plus JSON brackets, leaving two batches above the limit.
    limit = len(batch().model_dump_json().encode()) + 2
    monkeypatch.setattr(runner_spool, "MAX_UPLOAD_BYTES", limit)
    spool = RunnerSpool(tmp_path / "runner.sqlite3")
    with pytest.raises(SpoolError, match="SPOOL_BATCH_TOO_LARGE"):
        spool.enqueue(batch(scope=SCOPE.model_copy(update={"project_id": "longer"})))
    spool.enqueue(batch())
    spool.enqueue(batch(2))

    def accept(scope, body, *, encoding):
        assert len(body) <= limit
        raw = gzip.decompress(body) if encoding == "gzip" else body
        assert len(raw) <= limit
        (row,) = json.loads(raw)
        return (key(row["sequence"]),)

    assert spool.upload_once(accept) == (key(),)
    assert spool.upload_once(accept) == (key(2),)


def test_oversize_compressed_body_falls_back_to_identity(tmp_path, monkeypatch):
    monkeypatch.setattr("pts_platform.runner_spool.gzip.compress", lambda *a, **kw: b"x" * 4194305)
    spool = RunnerSpool(tmp_path / "runner.sqlite3")
    spool.enqueue(batch())

    def accept(scope, body, *, encoding):
        assert encoding == "identity"
        assert unpack(body, encoding) == [batch().model_dump(mode="json")]
        return (key(),)

    assert spool.upload_once(accept) == (key(),)


def test_concurrent_producers_share_one_quota(tmp_path):
    path = tmp_path / "runner.sqlite3"

    def enqueue(sequence):
        try:
            RunnerSpool(path, max_batches=1).enqueue(batch(sequence))
        except SpoolError as exc:
            assert str(exc) == "SPOOL_FULL"
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(enqueue, (1, 2))) == [False, True]


def test_late_ack_preserves_new_local_record_and_other_batches(tmp_path):
    path = tmp_path / "runner.sqlite3"
    first, second = RunnerSpool(path), RunnerSpool(path)
    first.enqueue(batch())

    def delayed(scope, body, *, encoding):
        assert second.upload_once(lambda *args, **kwargs: (key(),)) == (key(),)
        second.enqueue(batch())
        second.enqueue(batch(2))
        return (key(),)

    assert first.upload_once(delayed) == (key(),)
    assert first.upload_once(lambda *args, **kwargs: (key(), key(2))) == (key(), key(2))


def test_timed_uploader_bounds_backoff_and_retries_same_batch(tmp_path, monkeypatch):
    from threading import Event

    import grpc
    from pts_platform import telemetry_uploader

    class Unavailable(grpc.RpcError):
        def code(self):
            return grpc.StatusCode.UNAVAILABLE

    class RecordedStop(Event):
        def wait(self, timeout=None):
            delays.append(timeout)
            if len(delays) == 5:
                self.set()
            return self.is_set()

    spool = RunnerSpool(tmp_path / "runner.sqlite3")
    spool.enqueue(batch())
    delays = []
    payloads = []

    def attempt(scope, body, *, encoding):
        payloads.append((scope, body, encoding))
        if len(payloads) <= 4:
            raise Unavailable()
        return (key(),)

    monkeypatch.setattr(telemetry_uploader.random, "uniform", lambda low, high: high)
    telemetry_uploader.run_uploads(spool, attempt, RecordedStop(), interval=1, max_backoff=4)
    assert delays == [1, 2, 4, 4, 1]
    assert payloads == [payloads[0]] * 5
    assert spool.upload_once(attempt) == ()


def test_schema_v2_batch_with_slo_counts_keeps_its_exact_payload(tmp_path):
    recorder = Recorder(**SCOPE.model_dump(), shard_id="s", attempt=1, slo_thresholds_us=(1000,))
    recorder.record_completed(NOW, "checkout", "success", 400)
    recorded = recorder.flush_before(NOW + timedelta(seconds=1))
    spool = RunnerSpool(tmp_path / "runner.sqlite3")
    spool.enqueue(recorded)

    def accept(scope, body, *, encoding):
        assert scope == SCOPE
        assert unpack(body, encoding) == [json.loads(recorded.model_dump_json())]
        return (key(),)

    assert spool.upload_once(accept) == (key(),)
