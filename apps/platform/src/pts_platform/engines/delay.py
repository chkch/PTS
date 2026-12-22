"""Compare the latency the client measured with the delay the Mock says it applied."""

from collections.abc import Sequence
from dataclasses import dataclass

from pts_platform.metrics.contract import MAX_UINT64

MAX_DELAY_MS = 2000

# Nearest-rank percentiles of the applied delay that the client's raw latency must reproduce.
DELAY_PERCENTILES = (50, 90, 99)
# A client latency is the Mock's delay plus the loopback, the engine's own timers and the
# scheduling of both processes. That overhead is never negative and, on a quiet host, a
# millisecond on average. Each bound is the larger of an absolute limit in ms and a
# relative one, so it also admits the coarser overhead a long delay or a busy host adds.
MEAN_OVERHEAD_MS = (5.0, 0.05)
PERCENTILE_OVERHEAD_MS = (20.0, 0.1)


def rank(count: int, percentile: int) -> int:
    """The 1-based nearest-rank position of a percentile among `count` values."""
    return -(-percentile * count // 100)


def applied_quantile(histogram: Sequence[int], position: int) -> int:
    """The delay in ms at the 1-based `position` of a histogram with one bin per ms."""
    seen = 0
    for ms, count in enumerate(histogram):
        seen += count
        if seen >= position:
            return ms
    raise ValueError("POSITION_BEYOND_HISTOGRAM")


@dataclass(frozen=True)
class DelayCheck:
    """The client's raw latencies against the Mock's applied delays over the same answers."""

    count: int
    applied_mean_ms: float
    client_mean_ms: float
    # (percentile, applied delay in ms, client latency in ms), in DELAY_PERCENTILES order.
    percentiles: tuple[tuple[int, int, float], ...]
    ok: bool

    def report(self) -> dict:
        """The check as plain JSON data."""
        return {
            "count": self.count,
            "applied_mean_ms": round(self.applied_mean_ms, 3),
            "client_mean_ms": round(self.client_mean_ms, 3),
            "percentiles": [
                (percentile, applied, round(client, 3))
                for percentile, applied, client in self.percentiles
            ],
            "ok": self.ok,
        }

    def summary(self) -> str:
        """One console line: both sides' percentiles and the mean overhead."""
        applied = "/".join(str(applied) for _, applied, _ in self.percentiles)
        client = "/".join(f"{client:.1f}" for _, _, client in self.percentiles)
        overhead = self.client_mean_ms - self.applied_mean_ms
        return (
            f"delays p50/p90/p99 ms mock {applied}, client {client}, "
            f"mean overhead {overhead:+.2f} ms"
        )


def valid_delays(histogram, expected: int) -> bool:
    """Bins are millisecond offsets from zero through the Mock's maximum delay."""
    return (
        isinstance(histogram, (list, tuple))
        and 0 < len(histogram) <= MAX_DELAY_MS + 1
        and expected > 0
        and all(type(n) is int and 0 <= n <= expected for n in histogram)
        and sum(histogram) == expected
    )


def check_delays(client_us: Sequence[int], histogram: Sequence[int]) -> DelayCheck:
    """Decide whether the client's raw latencies reproduce the Mock's applied delays.

    Both sides must cover the same answers. Every client latency is its own delay plus
    overhead, so the client's mean and percentiles cannot fall below the Mock's; on a quiet
    host they stay close above them.
    """
    count = len(client_us)
    if not valid_delays(histogram, count) or any(
        type(value) is not int or not 0 <= value <= MAX_UINT64 for value in client_us
    ):
        raise ValueError("DELAY_SAMPLE_INVALID")
    ordered = sorted(client_us)
    applied_mean = sum(ms * n for ms, n in enumerate(histogram)) * 1000 / count
    client_mean = sum(ordered) / count
    rows = tuple(
        (
            percentile,
            applied_quantile(histogram, rank(count, percentile)),
            ordered[rank(count, percentile) - 1],
        )
        for percentile in DELAY_PERCENTILES
    )
    # Bounds in microseconds: an absolute floor plus a share of the delay it is compared with.
    mean_bound = max(MEAN_OVERHEAD_MS[0] * 1000, MEAN_OVERHEAD_MS[1] * applied_mean)
    ok = 0 <= client_mean - applied_mean <= mean_bound and all(
        applied * 1000
        <= client
        <= applied * 1000
        + max(PERCENTILE_OVERHEAD_MS[0] * 1000, PERCENTILE_OVERHEAD_MS[1] * applied * 1000)
        for _, applied, client in rows
    )
    return DelayCheck(
        count,
        applied_mean / 1000,
        client_mean / 1000,
        tuple((p, applied, client / 1000) for p, applied, client in rows),
        ok,
    )
