"""Logical-batch deduplication, conservative watermark, and histogram arithmetic."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from .contract import BUCKET_COUNTS, BUCKET_UPPERS, MAX_UINT64, MetricBatch, frozen_thresholds
from .recorder import COUNTERS

PASS = "PASS"
FAIL = "FAIL"
INCONCLUSIVE = "INCONCLUSIVE"


def _rank(q: float, count: int) -> int:
    """Nearest-rank position of quantile `q` among `count` samples."""
    if type(q) not in {int, float} or not 0 < q <= 1:
        raise ValueError("QUANTILE_INVALID")
    # Use the decimal quantile and integer counts across the entire batch range.
    return math.ceil(Fraction(str(q)) * count)


@dataclass(frozen=True)
class Aggregate:
    scheduled: int
    sent: int
    completed: int
    success: int
    failed: int
    timeout: int
    dropped: int
    duration_sum_us: int
    duration_count: int
    bytes_sent: int
    bytes_received: int
    bucket_counts: tuple[int, ...]
    histogram_schema: int | None
    slo_counts: tuple[int, ...]
    slo_thresholds_us: tuple[int, ...]
    watermark: datetime | None
    incomplete: bool

    @property
    def art_us(self) -> float | None:
        return self.duration_sum_us / self.duration_count if self.duration_count else None

    def quantile(self, q: float) -> tuple[int, int | None] | None:
        """The [lower, upper] bucket that holds the nearest rank of `q`; None without samples."""
        rank = _rank(q, max(self.duration_count, 1))
        schema = self.histogram_schema
        if not self.duration_count or schema is None:
            return None
        uppers = BUCKET_UPPERS[schema]
        cumulative = 0
        for index, count in enumerate(self.bucket_counts):
            cumulative += count
            if cumulative >= rank:
                lower = 0 if index == 0 else uppers[index - 1]
                upper = uppers[index] if index < len(uppers) else None
                return lower, upper
        raise ValueError("METRIC_BUCKET_INVALID")

    def judge(self, q: float, limit_us: int, *, slo_thresholds: Sequence[int] | None = None) -> str:
        """Decide the absolute SLO "q-quantile <= limit_us" as PASS, FAIL or INCONCLUSIVE.

        A limit that is one of the run's frozen SLO thresholds is decided exactly from
        `slo_counts`. Any other limit uses the quantile interval; an interval that touches
        both sides of the limit, or an unbounded one, is INCONCLUSIVE.
        """
        rank = _rank(q, max(self.duration_count, 1))
        if type(limit_us) is not int or not 0 <= limit_us <= MAX_UINT64:
            raise ValueError("METRIC_SLO_INVALID")
        if (
            slo_thresholds is not None
            and frozen_thresholds(slo_thresholds) != self.slo_thresholds_us
        ):
            raise ValueError("METRIC_SLO_MISMATCH")
        if self.incomplete or not self.duration_count:
            return INCONCLUSIVE
        if limit_us in self.slo_thresholds_us:
            within = self.slo_counts[self.slo_thresholds_us.index(limit_us)]
            return PASS if within >= rank else FAIL
        lower, upper = self.quantile(q)
        if upper is None:
            return INCONCLUSIVE
        if upper <= limit_us:
            return PASS
        return FAIL if lower > limit_us else INCONCLUSIVE


def unique_batches(batches) -> tuple[MetricBatch, ...]:
    """Deduplicate exact retries in one scope, rejecting conflicting payloads."""
    dedup = {}
    scope = None
    for batch in batches:
        if not isinstance(batch, MetricBatch):
            raise ValueError("METRIC_BATCH_INVALID")
        current_scope = (batch.project_id, batch.run_id, batch.workload_id)
        if scope is not None and scope != current_scope:
            raise ValueError("METRIC_SCOPE_MISMATCH")
        scope = current_scope
        key = (*current_scope, batch.shard_id, batch.attempt, batch.sequence)
        if key in dedup and dedup[key] != batch:
            raise ValueError("METRIC_BATCH_CONFLICT")
        dedup[key] = batch
    return tuple(dedup.values())


def aggregate(batches, *, expected_producers=None) -> Aggregate:
    distinct = unique_batches(batches)
    # Bucket counts of different schemas and SLO counts of different lists are never merged.
    schema = thresholds = None
    for batch in distinct:
        if batch.points:
            current_schema = batch.points[0].histogram_schema
            if schema is not None and current_schema != schema:
                raise ValueError("METRIC_SCHEMA_MIXED")
            schema = current_schema
        if batch.points or batch.slo_thresholds_us:
            if thresholds is not None and batch.slo_thresholds_us != thresholds:
                raise ValueError("METRIC_SLO_MISMATCH")
            thresholds = batch.slo_thresholds_us
    totals = dict.fromkeys(COUNTERS, 0)
    buckets = [0] * BUCKET_COUNTS[schema] if schema else []
    slo_counts = [0] * len(thresholds or ())
    by_producer = {}
    incomplete = not distinct
    for batch in distinct:
        producer = (batch.shard_id, batch.attempt)
        by_producer.setdefault(producer, []).append(batch)
        incomplete |= batch.incomplete
        for point in batch.points:
            for name in COUNTERS:
                totals[name] += getattr(point, name)
            for index, count in enumerate(point.bucket_counts):
                buckets[index] += count
            for index, count in enumerate(point.slo_counts):
                slo_counts[index] += count
    if expected_producers is not None:
        expected = set(expected_producers)
        if not set(by_producer).issubset(expected):
            raise ValueError("METRIC_PRODUCER_UNEXPECTED")
        incomplete |= not expected.issubset(by_producer)
    watermarks = []
    for history in by_producer.values():
        history.sort(key=lambda item: item.sequence)
        if any(item.sequence != position for position, item in enumerate(history, start=1)):
            incomplete = True
        if any(
            later.watermark < earlier.watermark
            for earlier, later in zip(history, history[1:], strict=False)
        ):
            raise ValueError("METRIC_WATERMARK_INVALID")
        watermarks.append(history[-1].watermark)
    return Aggregate(
        **totals,
        bucket_counts=tuple(buckets),
        histogram_schema=schema,
        slo_counts=tuple(slo_counts),
        slo_thresholds_us=thresholds or (),
        watermark=min(watermarks) if watermarks else None,
        incomplete=incomplete,
    )
