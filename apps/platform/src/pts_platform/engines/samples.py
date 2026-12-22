"""Bounded k6 output shared by the HTTP, transaction and WebSocket collectors."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pts_platform.http_spec.models import strict_json
from pts_platform.metrics import Aggregate, MetricBatch, aggregate
from pts_platform.metrics.contract import MAX_UINT64

from .process import MAX_PROCESS_SECONDS

MAX_SAMPLE_POINTS = 2_000_000
MAX_SAMPLE_BYTES = 512 * 1024 * 1024
MAX_LINE_BYTES = 64 * 1024
MAX_SAMPLE_SPAN = timedelta(minutes=30)


def read_summary(workdir: Path) -> str:
    with (workdir / "result.json").open("rb") as stream:
        raw = stream.read(MAX_LINE_BYTES + 1)
    return raw.decode("utf-8") if len(raw) <= MAX_LINE_BYTES else ""


def k6_summary(content: str, exit_code: int, keys: set[str]) -> dict | None:
    if type(exit_code) is not int or exit_code != 0:
        return None
    try:
        data = strict_json(content)
    except (ValueError, TypeError, RecursionError, OverflowError):
        return None
    if (
        not isinstance(data, dict)
        or data.keys() != keys
        or data["engine"] != "k6"
        or any(
            type(data[key]) is not int or not 0 <= data[key] <= MAX_UINT64
            for key in keys - {"engine"}
        )
    ):
        return None
    return data


def samples_from(path: Path, metrics: frozenset[str], *, trends=frozenset()):
    """Yield selected samples only. Stop at the first gap in verifiable evidence.

    Bound individual reads as well as total bytes, points (including result counters)
    and the span of per-second windows. A single sample cannot expand into a large loop.
    """
    observed = datetime.now(UTC)
    earliest = latest = None
    remaining = MAX_SAMPLE_BYTES
    points = 0
    try:
        with path.open("rb") as stream:
            while line := stream.readline(min(remaining, MAX_LINE_BYTES) + 1):
                remaining -= len(line)
                if remaining < 0 or len(line) > MAX_LINE_BYTES:
                    raise ValueError("METRIC_SAMPLE_LIMIT")
                point = json.loads(line)
                if point["type"] != "Point" or point["metric"] not in metrics:
                    continue
                points += 1
                if points > MAX_SAMPLE_POINTS:
                    raise ValueError("METRIC_SAMPLE_LIMIT")
                metric, data = point["metric"], point["data"]
                stamp = datetime.fromisoformat(data["time"])
                if stamp.utcoffset() is None:
                    raise ValueError("METRIC_TIME_INVALID")
                at = stamp.astimezone(UTC)
                earliest = min(earliest, at) if earliest else at
                latest = max(latest, at) if latest else at
                if at > observed or latest - earliest > MAX_SAMPLE_SPAN:
                    raise ValueError("METRIC_TIME_INVALID")
                value, tags = data["value"], data.get("tags", {})
                # Durations are in microseconds (HTTP) or milliseconds (WS). The
                # inequality also rejects floating-point NaN and infinities.
                if (
                    (type(value) is not int and not (metric in trends and type(value) is float))
                    or not 0 <= value <= MAX_PROCESS_SECONDS * 1_000_000
                    or not isinstance(tags, dict)
                ):
                    raise ValueError("METRIC_SAMPLE_INVALID")
                if metric in {"dropped_iterations", "pts_ws_ack_timeout"} and value > 1:
                    points += value - 1
                    if points > MAX_SAMPLE_POINTS:
                        raise ValueError("METRIC_SAMPLE_LIMIT")
                yield at, metric, value, tags
    except (KeyError, TypeError, AttributeError, OverflowError, RecursionError) as exc:
        raise ValueError("METRIC_SAMPLE_INVALID") from exc


def mark_loss(batches: list[MetricBatch]) -> Aggregate:
    """Preserve an end-of-file or summary mismatch when these batches are replayed."""
    if batches:
        batches[-1] = batches[-1].model_copy(update={"incomplete": True})
    return aggregate(batches)
