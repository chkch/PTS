"""Immutable, strict one-second metric schema; no raw URLs or request values."""

import bisect
from datetime import datetime, timedelta
from itertools import accumulate
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
    model_serializer,
    model_validator,
)

# Schema v1 bounds stay readable for history only. New recording uses the v2 log buckets (ADR 24).
BUCKET_UPPERS_V1_US = (
    0,
    100,
    250,
    500,
    1000,
    2000,
    5000,
    10000,
    20000,
    30000,
    50000,
    75000,
    100000,
    150000,
    200000,
    300000,
    500000,
    1000000,
    2000000,
    5000000,
    10000000,
)
V2_MIN_US = 100
V2_MAX_US = 10_000_000


def _v2_uppers() -> tuple[int, ...]:
    """ceil(V2_MIN_US × 1.05^i) for every i whose bound stays at or below V2_MAX_US.

    1.05 = 21/20, so each bound is the exact rational 100 × 21^i / 20^i; integer arithmetic
    keeps the round-up identical on every platform.
    """
    uppers = []
    exponent = 0
    while (upper := -(-V2_MIN_US * 21**exponent // 20**exponent)) <= V2_MAX_US:
        uppers.append(upper)
        exponent += 1
    return tuple(uppers)


BUCKET_UPPERS_V2_US = _v2_uppers()
BUCKET_UPPERS = {1: BUCKET_UPPERS_V1_US, 2: BUCKET_UPPERS_V2_US}
BUCKET_COUNTS = {schema: len(uppers) + 1 for schema, uppers in BUCKET_UPPERS.items()}
MAX_UINT64 = (1 << 64) - 1
UInt = Annotated[StrictInt, Field(ge=0, le=MAX_UINT64)]
Sequence = Annotated[StrictInt, Field(gt=0, le=MAX_UINT64)]
Attempt = Annotated[StrictInt, Field(gt=0, le=(1 << 32) - 1)]
ID = Annotated[StrictStr, Field(min_length=1, max_length=128, pattern=r"^\S+$")]
Operation = Annotated[StrictStr, Field(pattern=r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")]
Protocol = Literal["http", "ws", "grpc", "kafka"]
MetricKind = Literal["request", "transaction", "message"]
StatusClass = Literal["all", "success", "failed", "timeout"]


def bucket_index(duration_us: int, histogram_schema: int = 2) -> int:
    """Upper-closed buckets: the last bucket holds every sample above the final bound."""
    if type(duration_us) is not int or not 0 <= duration_us <= MAX_UINT64:
        raise ValueError("DURATION_INVALID")
    if type(histogram_schema) is not int or histogram_schema not in BUCKET_UPPERS:
        raise ValueError("METRIC_SCHEMA_INVALID")
    return bisect.bisect_left(BUCKET_UPPERS[histogram_schema], duration_us)


def frozen_thresholds(values) -> tuple[int, ...]:
    """Consume the input once, preserving order and rejecting bools and coerced values."""
    if isinstance(values, (str, bytes, dict, set, frozenset)):
        raise ValueError("METRIC_SLO_INVALID")
    try:
        thresholds = tuple(values)
    except TypeError:
        raise ValueError("METRIC_SLO_INVALID") from None
    if any(type(t) is not int or not 0 <= t <= MAX_UINT64 for t in thresholds):
        raise ValueError("METRIC_SLO_INVALID")
    return thresholds


def utc_second(value):
    if (
        not hasattr(value, "utcoffset")
        or value.utcoffset() != timedelta(0)
        or value.microsecond != 0
    ):
        raise ValueError("METRIC_TIME_INVALID")
    return value


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, validate_default=True, hide_input_in_errors=True
    )


class MetricPoint(Contract):
    ts: Annotated[datetime, Field(strict=True)]
    operation: Operation
    protocol: Protocol = "http"
    metric_kind: MetricKind = "request"
    status_class: StatusClass = "all"
    histogram_schema: Literal[1, 2] = 1
    bucket_counts: tuple[UInt, ...] = (0,) * BUCKET_COUNTS[1]
    # One count per SLO threshold frozen for the run, in the frozen list's order.
    slo_counts: tuple[UInt, ...] = ()
    scheduled: UInt = 0
    sent: UInt = 0
    completed: UInt = 0
    success: UInt = 0
    failed: UInt = 0
    timeout: UInt = 0
    dropped: UInt = 0
    duration_sum_us: UInt = 0
    duration_count: UInt = 0
    bytes_sent: UInt = 0
    bytes_received: UInt = 0

    @field_validator("histogram_schema", mode="before")
    @classmethod
    def strict_schema(cls, value):
        if type(value) is not int:
            raise ValueError("METRIC_SCHEMA_INVALID")
        return value

    @model_serializer(mode="wrap", when_used="json")
    def wire_format(self, serialize):
        data = serialize(self)
        # ClickHouse and the disk spool compare canonical bytes when a v1 upload retries.
        if self.histogram_schema == 1:
            data.pop("slo_counts", None)
        return data

    @model_validator(mode="after")
    def coherent(self) -> Self:
        utc_second(self.ts)
        if (
            len(self.bucket_counts) != BUCKET_COUNTS[self.histogram_schema]
            or sum(self.bucket_counts) != self.duration_count
        ):
            raise ValueError("METRIC_BUCKET_INVALID")
        if (self.histogram_schema == 1 and self.slo_counts) or any(
            count > self.duration_count for count in self.slo_counts
        ):
            raise ValueError("METRIC_SLO_INVALID")
        if self.status_class == "all":
            if any(
                (
                    self.completed,
                    self.success,
                    self.failed,
                    self.timeout,
                    self.duration_sum_us,
                    self.duration_count,
                    self.bytes_sent,
                    self.bytes_received,
                )
            ):
                raise ValueError("METRIC_COUNTER_INVALID")
        else:
            if any((self.scheduled, self.sent, self.dropped)) or (
                self.completed == 0
                or self.completed != self.success + self.failed
                or self.duration_count != self.completed
                or self.timeout > self.failed
            ):
                raise ValueError("METRIC_COUNTER_INVALID")
            if self.status_class == "success" and (self.success != self.completed or self.failed):
                raise ValueError("METRIC_COUNTER_INVALID")
            if self.status_class == "failed" and (self.failed != self.completed or self.timeout):
                raise ValueError("METRIC_COUNTER_INVALID")
            if self.status_class == "timeout" and (
                self.failed != self.completed or self.timeout != self.completed
            ):
                raise ValueError("METRIC_COUNTER_INVALID")
        return self


class MetricBatch(Contract):
    project_id: ID
    run_id: ID
    workload_id: ID
    shard_id: ID
    attempt: Attempt
    sequence: Sequence
    watermark: Annotated[datetime, Field(strict=True)]
    incomplete: StrictBool = False
    points: tuple[MetricPoint, ...] = ()
    # Carry the frozen order once per batch. Omit an empty list for v1 byte compatibility.
    slo_thresholds_us: tuple[UInt, ...] = Field(default=(), exclude_if=lambda values: not values)

    @model_validator(mode="after")
    def coherent(self) -> Self:
        utc_second(self.watermark)
        # One producer flush carries one schema and one frozen SLO list.
        if len({p.histogram_schema for p in self.points}) > 1:
            raise ValueError("METRIC_SCHEMA_MIXED")
        if any(len(p.slo_counts) != len(self.slo_thresholds_us) for p in self.points):
            raise ValueError("METRIC_SLO_MISMATCH")
        if self.slo_thresholds_us:
            self._check_slo_counts()
        keys = [(p.ts, p.operation, p.protocol, p.metric_kind, p.status_class) for p in self.points]
        if (
            len(set(keys)) != len(keys)
            or keys != sorted(keys)
            or any(p.ts > self.watermark for p in self.points)
        ):
            raise ValueError("METRIC_BATCH_INVALID")
        return self

    def _check_slo_counts(self) -> None:
        # Exact counts must be cumulative when ordered by threshold and agree with
        # all buckets entirely below or above the limit, including exact edges.
        limits = sorted((limit, i) for i, limit in enumerate(self.slo_thresholds_us))
        for point in self.points:
            cumulative = tuple(accumulate(point.bucket_counts, initial=0))
            previous_limit, previous_count = -1, 0
            for limit, i in limits:
                count = point.slo_counts[i]
                lower = bisect.bisect_right(BUCKET_UPPERS_V2_US, limit)
                upper = bisect.bisect_left(BUCKET_UPPERS_V2_US, limit) + 1
                if (
                    count < previous_count
                    or (limit == previous_limit and count != previous_count)
                    or not cumulative[lower] <= count <= cumulative[upper]
                    or (limit == MAX_UINT64 and count != point.duration_count)
                ):
                    raise ValueError("METRIC_SLO_INVALID")
                previous_limit, previous_count = limit, count
