"""Unified one-second metric windows, exact counts, and bounded quantiles."""

from datetime import UTC, datetime, timedelta

import pytest
from pts_platform.metrics import (
    BUCKET_UPPERS_US,
    MetricBatch,
    MetricPoint,
    Recorder,
    aggregate,
    bucket_index,
)

T0 = datetime(2026, 12, 11, 0, 0, 0, tzinfo=UTC)


def recorder(shard="s"):
    return Recorder(project_id="p", run_id="r", workload_id="w", shard_id=shard, attempt=1)


def test_fixed_non_cumulative_buckets_have_one_overflow():
    assert BUCKET_UPPERS_US[0] == 0
    assert BUCKET_UPPERS_US[-1] == 10_000_000
    assert bucket_index(0) == 0
    assert bucket_index(100) == 1
    assert bucket_index(101) == 2
    assert bucket_index(10_000_001) == len(BUCKET_UPPERS_US)
    for value in (-1, True, 1.0):
        with pytest.raises(ValueError, match="DURATION_INVALID"):
            bucket_index(value)


def test_recorder_separates_flow_and_completion_counts_across_seconds():
    r = recorder()
    r.record_scheduled(T0, "checkout")
    r.record_sent(T0, "checkout")
    r.record_dropped(T0, "checkout")
    r.record_completed(T0 + timedelta(seconds=1), "checkout", "success", 100, 12, 34)
    r.record_completed(T0 + timedelta(seconds=1), "checkout", "timeout", 1000, 0, 0)
    batch = r.flush_before(T0 + timedelta(seconds=2))
    assert batch.sequence == 1
    assert batch.watermark == T0 + timedelta(seconds=1)
    assert len(batch.points) == 3
    total = aggregate((batch,))
    assert (
        total.scheduled,
        total.sent,
        total.completed,
        total.success,
        total.failed,
        total.timeout,
        total.dropped,
    ) == (1, 1, 2, 1, 1, 1, 1)
    assert (total.duration_sum_us, total.duration_count, total.art_us) == (1100, 2, 550)
    assert total.bytes_sent == 12 and total.bytes_received == 34
    assert sum(total.bucket_counts) == 2
    assert total.bucket_counts[bucket_index(100)] == 1
    assert total.bucket_counts[bucket_index(1000)] == 1
    with pytest.raises(ValueError, match="LATE_METRIC"):
        r.record_sent(T0, "checkout")


def test_batch_dedup_out_of_order_gap_and_watermark():
    a, b = recorder("a"), recorder("b")
    a.record_completed(T0, "op", "success", 100)
    first = a.flush_before(T0 + timedelta(seconds=1))
    a.record_completed(T0 + timedelta(seconds=1), "op", "success", 1000)
    second = a.flush_before(T0 + timedelta(seconds=2))
    b.record_completed(T0, "op", "failed", 500)
    other = b.flush_before(T0 + timedelta(seconds=1))
    total = aggregate((second, other, first, second))
    assert (total.completed, total.success, total.failed) == (3, 2, 1)
    assert total.watermark == T0
    assert total.incomplete is False
    assert aggregate((second, other)).incomplete is True
    conflicting = second.model_copy(update={"incomplete": True})
    with pytest.raises(ValueError, match="METRIC_BATCH_CONFLICT"):
        aggregate((second, conflicting))


def test_quantile_merges_buckets_and_reports_overflow_interval():
    a, b = recorder("a"), recorder("b")
    a.record_completed(T0, "op", "success", 100)
    b.record_completed(T0, "op", "success", 1000)
    merged = aggregate(
        (a.flush_before(T0 + timedelta(seconds=1)), b.flush_before(T0 + timedelta(seconds=1)))
    )
    assert merged.quantile(0.95) == (500, 1000)
    assert merged.art_us == 550
    c = recorder("c")
    c.record_completed(T0, "op", "success", 20_000_000)
    overflow = aggregate((c.flush_before(T0 + timedelta(seconds=1)),))
    assert overflow.quantile(0.99) == (10_000_000, None)
    with pytest.raises(ValueError, match="QUANTILE_INVALID"):
        merged.quantile(0)


@pytest.mark.parametrize(
    ("q", "lower_count", "upper_count", "expected"),
    [
        (0.5, 2**53, 2**53 + 1, (0, 100)),
        (0.5, 2**64 - 2, 2**64 - 1, (0, 100)),
        (0.07, 7, 93, (0, 0)),
    ],
)
def test_quantile_uses_exact_nearest_rank(q, lower_count, upper_count, expected):
    batches = []
    for shard, duration, count in zip(("a", "b"), (0, 1), (lower_count, upper_count), strict=True):
        buckets = [0] * (len(BUCKET_UPPERS_US) + 1)
        buckets[bucket_index(duration)] = count
        point = MetricPoint(
            ts=T0,
            operation="op",
            status_class="success",
            completed=count,
            success=count,
            duration_sum_us=duration * count,
            duration_count=count,
            bucket_counts=tuple(buckets),
        )
        batches.append(
            MetricBatch(
                project_id="p",
                run_id="r",
                workload_id="w",
                shard_id=shard,
                attempt=1,
                sequence=1,
                watermark=T0,
                points=(point,),
            )
        )
    assert aggregate(batches).quantile(q) == expected


def test_strict_contract_rejects_missing_or_inconsistent_data():
    r = recorder()
    with pytest.raises(ValueError):
        r.record_completed(T0.replace(tzinfo=None), "op", "success", 1)
    with pytest.raises(ValueError):
        r.record_completed(T0, "op", "success", -1)
    with pytest.raises(ValueError):
        r.record_completed(T0, "op", "success", 1, True, 0)
    batch = r.flush_before(T0 + timedelta(seconds=1))
    assert batch.points == ()
    assert aggregate((batch,)).art_us is None
    assert aggregate((batch,)).quantile(0.5) is None
    with pytest.raises(ValueError):
        MetricPoint.model_validate({"ts": T0, "operation": "op", "bucket_counts": [0]})
    with pytest.raises(ValueError):
        MetricBatch.model_validate(
            batch.model_dump() | {"watermark": T0 + timedelta(milliseconds=1)}
        )


def test_overflow_rejected_before_mutating_window_and_missing_shard_is_incomplete():
    r = recorder()
    r.record_completed(T0, "op", "success", 2**64 - 1)
    with pytest.raises(ValueError, match="METRIC_COUNTER_OVERFLOW"):
        r.record_completed(T0, "op", "success", 1)
    batch = r.flush_before(T0 + timedelta(seconds=1))
    assert aggregate((batch,)).completed == 1
    assert batch.incomplete is True
    healthy = recorder().flush_before(T0 + timedelta(seconds=1))
    assert aggregate((healthy,), expected_producers={("s", 1)}).incomplete is False
    assert aggregate((healthy,), expected_producers={("s", 1), ("missing", 1)}).incomplete is True
    with pytest.raises(ValueError, match="DURATION_INVALID"):
        bucket_index(2**64)


def test_recorder_can_propagate_loss_without_inventing_samples():
    r = recorder()
    r.record_sent(T0, "op")
    r.mark_incomplete()
    first = r.flush_before(T0 + timedelta(seconds=1))
    assert first.incomplete is True
    assert aggregate((first,)).sent == 1
    assert aggregate((first,)).completed == 0
    second = r.flush_before(T0 + timedelta(seconds=2))
    assert second.incomplete is False
    with pytest.raises(ValueError, match="LATE_METRIC"):
        r.record_sent(T0, "op")
    third = r.flush_before(T0 + timedelta(seconds=3))
    assert third.incomplete is True


def test_batch_json_roundtrip_preserves_retry_identity():
    r = recorder()
    r.record_completed(T0, "op", "success", 250)
    batch = r.flush_before(T0 + timedelta(seconds=1))
    restored = MetricBatch.model_validate_json(batch.model_dump_json())
    assert restored == batch
    assert aggregate((batch, restored)).completed == 1


def test_invalid_bytes_do_not_poison_later_flush():
    r = recorder()
    with pytest.raises(ValueError, match="METRIC_BYTES_INVALID"):
        r.record_completed(T0, "op", "success", 1, 2**64, 0)
    batch = r.flush_before(T0 + timedelta(seconds=1))
    assert batch.points == ()


def test_sparse_large_sequence_is_incomplete_without_expanding_the_gap():
    batch = recorder().flush_before(T0 + timedelta(seconds=1))
    sparse = MetricBatch.model_validate(batch.model_dump() | {"sequence": 10**18})
    assert aggregate((sparse,)).incomplete is True
    with pytest.raises(ValueError):
        MetricBatch.model_validate(batch.model_dump() | {"sequence": 2**64})
    with pytest.raises(ValueError):
        MetricBatch.model_validate(batch.model_dump() | {"attempt": 2**32})
