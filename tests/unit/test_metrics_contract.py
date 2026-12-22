"""Unified one-second metric windows, exact counts, and bounded quantiles."""

import json
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from math import ceil

import pytest
from pts_platform.metrics import (
    BUCKET_COUNTS,
    BUCKET_UPPERS_V1_US,
    BUCKET_UPPERS_V2_US,
    FAIL,
    INCONCLUSIVE,
    PASS,
    MetricBatch,
    MetricPoint,
    Recorder,
    aggregate,
    bucket_index,
)

T0 = datetime(2026, 12, 11, 0, 0, 0, tzinfo=UTC)


def recorder(shard="s", **kwargs):
    return Recorder(
        project_id="p", run_id="r", workload_id="w", shard_id=shard, attempt=1, **kwargs
    )


def counted_batches(schema, durations, counts):
    """One success point per shard holding `count` samples of one duration."""
    batches = []
    for shard, duration, count in zip(("a", "b"), durations, counts, strict=True):
        buckets = [0] * BUCKET_COUNTS[schema]
        buckets[bucket_index(duration, schema)] = count
        batches.append(
            MetricBatch(
                project_id="p",
                run_id="r",
                workload_id="w",
                shard_id=shard,
                attempt=1,
                sequence=1,
                watermark=T0,
                points=(
                    MetricPoint(
                        ts=T0,
                        operation="op",
                        histogram_schema=schema,
                        status_class="success",
                        completed=count,
                        success=count,
                        duration_sum_us=duration * count,
                        duration_count=count,
                        bucket_counts=tuple(buckets),
                    ),
                ),
            )
        )
    return batches


def recorded(*groups, thresholds=()):
    """Aggregate one window per (shard, durations) group recorded by the v2 SDK."""
    batches = []
    for shard, durations in groups:
        r = recorder(shard, slo_thresholds_us=thresholds)
        for duration in durations:
            r.record_completed(T0, "op", "success", duration)
        batches.append(r.flush_before(T0 + timedelta(seconds=1)))
    return aggregate(batches)


def test_v1_bounds_stay_readable_for_history_only():
    assert BUCKET_UPPERS_V1_US[0] == 0
    assert BUCKET_UPPERS_V1_US[-1] == 10_000_000
    assert BUCKET_COUNTS == {1: 22, 2: 237}
    assert bucket_index(0, 1) == 0
    assert bucket_index(100, 1) == 1
    assert bucket_index(101, 1) == 2
    assert bucket_index(10_000_001, 1) == len(BUCKET_UPPERS_V1_US)


def oracle(exponent):
    """ceil(100 × 1.05^exponent) with exact rationals, independent of the implementation."""
    return ceil(Fraction(100) * Fraction(105, 100) ** exponent)


def test_v2_bounds_are_ceil_of_1_05_powers_with_underflow_and_overflow():
    assert BUCKET_UPPERS_V2_US[:4] == (100, 105, 111, 116)
    assert len(BUCKET_UPPERS_V2_US) == 236
    assert 9_000_000 < BUCKET_UPPERS_V2_US[-1] <= 10_000_000
    assert BUCKET_UPPERS_V2_US == tuple(oracle(i) for i in range(len(BUCKET_UPPERS_V2_US)))
    assert BUCKET_UPPERS_V2_US[-1] <= 10_000_000 < oracle(len(BUCKET_UPPERS_V2_US))
    # Each bucket is at most 5 % wide plus the one-microsecond round-up of its bound.
    buckets = tuple(zip(BUCKET_UPPERS_V2_US, BUCKET_UPPERS_V2_US[1:], strict=False))
    assert all((upper - lower) * 100 <= 5 * lower + 100 for lower, upper in buckets)


def test_v2_bucket_index_is_upper_closed_below_one_hundred_and_overflows_above_ten_seconds():
    assert bucket_index(0) == 0
    assert bucket_index(99) == 0
    assert bucket_index(100) == 0
    assert bucket_index(101) == 1
    assert bucket_index(105) == 1
    assert bucket_index(106) == 2
    assert bucket_index(BUCKET_UPPERS_V2_US[-1]) == len(BUCKET_UPPERS_V2_US) - 1
    assert bucket_index(10_000_000) == len(BUCKET_UPPERS_V2_US)
    assert bucket_index(10_000_001) == len(BUCKET_UPPERS_V2_US)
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
    assert {point.histogram_schema for point in batch.points} == {2}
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
    assert (total.histogram_schema, total.slo_counts) == (2, ())
    assert len(total.bucket_counts) == BUCKET_COUNTS[2]
    assert sum(total.bucket_counts) == 2
    assert total.bucket_counts[bucket_index(100)] == 1
    assert total.bucket_counts[bucket_index(1000)] == 1
    with pytest.raises(ValueError, match="LATE_METRIC"):
        r.record_sent(T0, "checkout")


def test_recorder_counts_slo_thresholds_in_frozen_order_and_sums_after_dedup():
    thresholds = (1000, 100)
    a = recorder("a", slo_thresholds_us=thresholds)
    a.record_completed(T0, "op", "success", 100)
    a.record_completed(T0, "op", "success", 101)
    a.record_completed(T0, "op", "failed", 1000)
    a.record_sent(T0, "op")
    b = recorder("b", slo_thresholds_us=thresholds)
    b.record_completed(T0, "op", "timeout", 1001)
    first = a.flush_before(T0 + timedelta(seconds=1))
    other = b.flush_before(T0 + timedelta(seconds=1))

    assert [(p.status_class, p.slo_counts) for p in first.points] == [
        ("all", (0, 0)),
        ("failed", (1, 0)),
        ("success", (2, 1)),
    ]
    total = aggregate((first, other, first))
    assert (total.slo_counts, total.duration_count) == ((3, 1), 4)


@pytest.mark.parametrize("thresholds", [(1.0,), (-1,), (True,), ("100",), (2**64,)])
def test_recorder_rejects_invalid_slo_thresholds(thresholds):
    with pytest.raises(ValueError, match="METRIC_SLO_INVALID"):
        recorder(slo_thresholds_us=thresholds)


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
    assert merged.quantile(0.95) == (991, 1041)
    assert merged.art_us == 550
    c = recorder("c")
    c.record_completed(T0, "op", "success", 20_000_000)
    overflow = aggregate((c.flush_before(T0 + timedelta(seconds=1)),))
    assert overflow.quantile(0.99) == (BUCKET_UPPERS_V2_US[-1], None)
    with pytest.raises(ValueError, match="QUANTILE_INVALID"):
        merged.quantile(0)


@pytest.mark.parametrize(
    ("schema", "q", "counts", "expected"),
    [
        (1, 0.5, (2**53, 2**53 + 1), (0, 100)),
        (1, 0.5, (2**64 - 2, 2**64 - 1), (0, 100)),
        (1, 0.07, (7, 93), (0, 0)),
        (2, 0.5, (2**53, 2**53 + 1), (100, 105)),
        (2, 0.07, (7, 93), (0, 100)),
    ],
)
def test_quantile_uses_exact_nearest_rank(schema, q, counts, expected):
    durations = (0, 1) if schema == 1 else (100, 101)
    assert aggregate(counted_batches(schema, durations, counts)).quantile(q) == expected


def test_history_v1_data_reads_with_v1_bounds_and_never_merges_with_v2():
    history = aggregate(counted_batches(1, (1100, 1100), (1, 1)))
    assert (history.histogram_schema, history.slo_counts) == (1, ())
    assert history.quantile(0.5) == (1000, 2000)
    with pytest.raises(ValueError, match="METRIC_SLO_MISMATCH"):
        history.judge(0.5, 250, slo_thresholds=(250,))

    legacy = {
        "ts": T0.isoformat(),
        "operation": "op",
        "status_class": "success",
        "completed": 1,
        "success": 1,
        "duration_sum_us": 250,
        "duration_count": 1,
        "bucket_counts": [0, 0, 1] + [0] * 19,
    }
    # History payloads predate both keys and keep arriving as JSON strings.
    restored = MetricPoint.model_validate_json(json.dumps(legacy))
    assert (restored.histogram_schema, restored.slo_counts) == (1, ())
    assert restored.ts == T0

    fresh = recorder("c")
    fresh.record_sent(T0, "op")
    fresh.record_completed(T0, "op", "success", 400)
    current = fresh.flush_before(T0 + timedelta(seconds=1))
    flow = next(p for p in current.points if p.status_class == "all")
    history_points = counted_batches(1, (250, 250), (1, 1))[0].points
    with pytest.raises(ValueError, match="METRIC_SCHEMA_MIXED"):
        aggregate((*counted_batches(1, (250, 250), (1, 1)), current))
    with pytest.raises(ValueError, match="METRIC_SCHEMA_MIXED"):
        MetricBatch.model_validate(current.model_dump() | {"points": (flow, *history_points)})


def test_contract_rejects_inconsistent_bucket_and_slo_shapes():
    r = recorder(slo_thresholds_us=(100,))
    r.record_sent(T0, "op")
    r.record_completed(T0, "op", "success", 100)
    batch = r.flush_before(T0 + timedelta(seconds=1))
    flow = next(p for p in batch.points if p.status_class == "all")
    done = next(p for p in batch.points if p.status_class == "success")
    values = done.model_dump()
    with pytest.raises(ValueError, match="METRIC_BUCKET_INVALID"):
        MetricPoint.model_validate(values | {"histogram_schema": 1})
    with pytest.raises(ValueError, match="METRIC_BUCKET_INVALID"):
        MetricPoint.model_validate(values | {"bucket_counts": [0] * BUCKET_COUNTS[1]})
    with pytest.raises(ValueError):
        MetricPoint.model_validate(values | {"histogram_schema": 3})
    with pytest.raises(ValueError, match="METRIC_SLO_INVALID"):
        MetricPoint.model_validate(values | {"slo_counts": [2]})
    with pytest.raises(ValueError, match="METRIC_SLO_MISMATCH"):
        MetricBatch.model_validate(
            batch.model_dump() | {"points": (flow, done.model_copy(update={"slo_counts": ()}))}
        )
    with pytest.raises(ValueError, match="METRIC_SCHEMA_MIXED"):
        MetricBatch.model_validate(
            batch.model_dump()
            | {"points": (*counted_batches(1, (250, 250), (1, 1))[0].points, flow)}
        )


def test_aggregate_rejects_mixed_slo_shapes_between_producers():
    def batch(shard, thresholds):
        r = recorder(shard, slo_thresholds_us=thresholds)
        r.record_completed(T0, "op", "success", 100)
        return r.flush_before(T0 + timedelta(seconds=1))

    with pytest.raises(ValueError, match="METRIC_SLO_MISMATCH"):
        aggregate((batch("a", (100,)), batch("b", ())))

    for different in ((1000, 100), (100, 999)):
        with pytest.raises(ValueError, match="METRIC_SLO_MISMATCH"):
            aggregate((batch("a", (100, 1000)), batch("b", different)))


def test_frozen_slo_values_survive_a_roundtrip_and_cannot_be_relabelled():
    r = recorder(slo_thresholds_us=iter([1000, 100]))
    r.record_completed(T0, "op", "success", 500)
    batch = r.flush_before(T0 + timedelta(seconds=1))
    restored = MetricBatch.model_validate_json(batch.model_dump_json())
    report = aggregate([restored])
    assert report.slo_counts == (1, 0)
    assert report.judge(1, 100) == FAIL
    assert report.judge(1, 100, slo_thresholds=(1000, 100)) == FAIL
    with pytest.raises(ValueError, match="METRIC_SLO_MISMATCH"):
        report.judge(1, 100, slo_thresholds=(100, 1000))
    with pytest.raises(ValueError, match="METRIC_SLO_MISMATCH"):
        report.judge(1, 100, slo_thresholds=())
    data = json.loads(batch.model_dump_json())
    data["points"][0]["slo_counts"] = [0, 1]
    with pytest.raises(ValueError, match="METRIC_SLO_INVALID"):
        MetricBatch.model_validate_json(json.dumps(data))
    data["points"][0]["slo_counts"] = [1, 1]
    with pytest.raises(ValueError, match="METRIC_SLO_INVALID"):
        MetricBatch.model_validate_json(json.dumps(data))


def test_incomplete_metrics_never_make_an_slo_decision():
    r = recorder(slo_thresholds_us=(1000,))
    r.record_completed(T0, "op", "success", 500)
    batch = r.flush_before(T0 + timedelta(seconds=1))
    for report in (
        aggregate([batch], expected_producers={("s", 1), ("missing", 1)}),
        aggregate([batch.model_copy(update={"incomplete": True})]),
        aggregate([batch.model_copy(update={"sequence": 2})]),
    ):
        assert report.incomplete
        for limit in (1000, 1, 2000):
            assert report.judge(1, limit, slo_thresholds=(1000,)) == INCONCLUSIVE


@pytest.mark.parametrize("invalid", [True, 1.0, -1, 2**64])
def test_gates_require_integer_microseconds_and_exact_schema_types(invalid):
    with pytest.raises(ValueError):
        MetricPoint(ts=T0, operation="op", histogram_schema=invalid)
    with pytest.raises(ValueError):
        bucket_index(1, invalid)
    with pytest.raises(ValueError):
        recorded(("a", [500])).judge(1, invalid)


def test_v1_points_cannot_claim_precise_slo_counts():
    done = counted_batches(1, (250, 250), (1, 1))[0].points[0]
    with pytest.raises(ValueError, match="METRIC_SLO_INVALID"):
        MetricPoint.model_validate(done.model_dump() | {"slo_counts": (1,)})


def test_gate_judges_absolute_slo_exactly_from_summed_slo_counts():
    thresholds = (994, 1000)
    report = recorded(("a", [995] * 99), ("b", [1002]), thresholds=thresholds)
    assert report.slo_counts == (0, 99)
    assert report.judge(0.99, 994, slo_thresholds=thresholds) is FAIL
    assert report.judge(0.99, 1000, slo_thresholds=thresholds) is PASS
    assert report.judge(1.0, 1000, slo_thresholds=thresholds) is FAIL
    failed = recorded(("a", [995] * 98), ("b", [1002] * 2), thresholds=thresholds)
    assert failed.judge(0.99, 1000, slo_thresholds=thresholds) is FAIL


def test_gate_falls_back_to_v2_intervals_and_reports_straddling_limits():
    within = recorded(("a", [900] * 99), ("b", [944]))
    assert within.quantile(0.99) == (899, 944)
    assert within.judge(0.99, 1000) is PASS
    assert within.judge(0.99, 944) is PASS
    assert within.judge(0.99, 898) is FAIL
    straddling = recorded(("a", [995] * 99), ("b", [1002]))
    assert straddling.quantile(0.99) == (991, 1041)
    assert straddling.judge(0.99, 1000) is INCONCLUSIVE
    assert straddling.judge(0.99, 1041) is PASS
    assert straddling.judge(0.99, 990) is FAIL
    # Buckets cannot decide a limit inside the bucket even when every sample is below it.
    assert recorded(("a", [995] * 99), ("b", [995])).judge(0.99, 1000) is INCONCLUSIVE
    assert recorded(("a", [1100])).judge(0.99, 1093) is INCONCLUSIVE
    assert recorded(("a", [1100])).judge(0.99, 1092) is FAIL

    assert recorded(("a", [995] * 99), ("b", [20_000_000])).judge(1.0, 10_000_000) is INCONCLUSIVE
    thresholds = (10_000_000,)
    overflow = recorded(("a", [995] * 99), ("b", [20_000_000]), thresholds=thresholds)
    assert overflow.judge(0.99, 10_000_000, slo_thresholds=thresholds) is PASS
    assert overflow.judge(1.0, 10_000_000, slo_thresholds=thresholds) is FAIL
    with pytest.raises(ValueError, match="QUANTILE_INVALID"):
        within.judge(0, 1000)


def test_gate_on_history_v1_data_uses_wide_v1_intervals():
    history = aggregate(counted_batches(1, (1100, 1100), (1, 1)))
    assert history.judge(0.5, 2000) is PASS
    assert history.judge(0.5, 1999) is INCONCLUSIVE
    assert history.judge(0.5, 1000) is INCONCLUSIVE
    assert history.judge(0.5, 999) is FAIL


def test_empty_report_is_inconclusive():
    empty = aggregate((recorder().flush_before(T0 + timedelta(seconds=1)),))
    assert empty.histogram_schema is None
    assert empty.judge(0.5, 1000) is INCONCLUSIVE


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
    r = recorder(slo_thresholds_us=(300,))
    r.record_completed(T0, "op", "success", 250)
    batch = r.flush_before(T0 + timedelta(seconds=1))
    restored = MetricBatch.model_validate_json(batch.model_dump_json())
    assert restored == batch
    assert aggregate((batch, restored)).completed == 1
    assert aggregate((batch, restored)).slo_counts == (1,)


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


def test_batched_counts_have_the_same_slo_and_histogram_as_individual_events():
    bulk, single = (recorder(slo_thresholds_us=(50, 100)) for _ in range(2))
    for target, count in ((bulk, 7), (single, 1)):
        for _ in range(7 // count):
            target.record_scheduled(T0, "op", count=count)
            target.record_dropped(T0, "op", count=count)
            target.record_completed(T0, "op", "timeout", 100, 2, 1, count=count)
    cutoff = T0 + timedelta(seconds=1)
    assert bulk.flush_before(cutoff) == single.flush_before(cutoff)


def test_batched_overflow_does_not_partially_record_the_event():
    target = recorder()
    target.record_completed(T0, "op", "timeout", 10)
    with pytest.raises(ValueError, match="METRIC_COUNTER_OVERFLOW"):
        target.record_completed(T0, "op", "timeout", 2**63, count=2)
    for invalid in (0, -1, True, 2**64):
        with pytest.raises(ValueError):
            target.record_scheduled(T0, "op", count=invalid)
    metrics = aggregate((target.flush_before(T0 + timedelta(seconds=1)),))
    assert metrics.incomplete and metrics.completed == 1 and metrics.duration_sum_us == 10


def test_first_batched_overflow_leaves_a_flushable_empty_window():
    target = recorder()
    with pytest.raises(ValueError, match="METRIC_COUNTER_OVERFLOW"):
        target.record_completed(T0, "op", "timeout", 2**63, count=2)
    batch = target.flush_before(T0 + timedelta(seconds=1))
    assert batch.incomplete and not batch.points
