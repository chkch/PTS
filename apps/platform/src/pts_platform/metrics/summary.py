"""Logical-batch deduplication, conservative watermark, and histogram arithmetic."""

import math
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from .contract import BUCKET_COUNT, BUCKET_UPPERS_US, MetricBatch
from .recorder import COUNTERS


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
    watermark: datetime | None
    incomplete: bool

    @property
    def art_us(self) -> float | None:
        return self.duration_sum_us / self.duration_count if self.duration_count else None

    def quantile(self, q: float) -> tuple[int, int | None] | None:
        if type(q) not in {int, float} or not math.isfinite(q) or not 0 < q <= 1:
            raise ValueError("QUANTILE_INVALID")
        if not self.duration_count:
            return None
        # Use the decimal quantile and integer counts across the entire batch range.
        rank = math.ceil(Fraction(str(q)) * self.duration_count)
        cumulative = 0
        for index, count in enumerate(self.bucket_counts):
            cumulative += count
            if cumulative >= rank:
                lower = 0 if index == 0 else BUCKET_UPPERS_US[index - 1]
                upper = BUCKET_UPPERS_US[index] if index < len(BUCKET_UPPERS_US) else None
                return lower, upper
        raise ValueError("METRIC_BUCKET_INVALID")


def aggregate(batches, *, expected_producers=None) -> Aggregate:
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
    totals = dict.fromkeys(COUNTERS, 0)
    buckets = [0] * BUCKET_COUNT
    by_producer = {}
    incomplete = not bool(dedup)
    for batch in dedup.values():
        producer = (batch.shard_id, batch.attempt)
        by_producer.setdefault(producer, []).append(batch)
        incomplete |= batch.incomplete
        for point in batch.points:
            for name in COUNTERS:
                totals[name] += getattr(point, name)
            for index, count in enumerate(point.bucket_counts):
                buckets[index] += count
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
        watermark=min(watermarks) if watermarks else None,
        incomplete=incomplete,
    )
