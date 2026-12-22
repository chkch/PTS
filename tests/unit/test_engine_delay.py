"""Distributed delay: the client's raw latencies against the Mock's per-millisecond histogram."""

import pytest
from pts_platform.engines.delay import (
    DELAY_PERCENTILES,
    applied_quantile,
    check_delays,
    rank,
)

# One hundred answers: fifty delayed 10 ms, thirty 20 ms and twenty 30 ms.
HISTOGRAM = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 50, 0, 0, 0, 0, 0, 0, 0, 0, 0, 30] + [0] * 9 + [20]


def latencies(overhead_us):
    """Client latencies in microseconds, each its delay plus `overhead_us`."""
    return [ms * 1000 + overhead_us for ms, count in enumerate(HISTOGRAM) for _ in range(count)]


def test_nearest_rank_and_histogram_quantiles():
    assert (rank(2000, 50), rank(2000, 90), rank(2000, 99)) == (1000, 1800, 1980)
    assert (rank(3, 50), rank(3, 90), rank(1, 99)) == (2, 3, 1)
    assert (
        applied_quantile(HISTOGRAM, 1),
        applied_quantile(HISTOGRAM, 50),
        applied_quantile(HISTOGRAM, 51),
    ) == (
        10,
        10,
        20,
    )
    assert (
        applied_quantile(HISTOGRAM, 80),
        applied_quantile(HISTOGRAM, 81),
        applied_quantile(HISTOGRAM, 100),
    ) == (
        20,
        30,
        30,
    )
    with pytest.raises(ValueError, match="POSITION_BEYOND_HISTOGRAM"):
        applied_quantile(HISTOGRAM, 101)


def test_client_latencies_reproduce_the_applied_delays_with_their_overhead():
    check = check_delays(latencies(500), HISTOGRAM)
    assert check.ok and check.count == 100
    assert (check.applied_mean_ms, check.client_mean_ms) == (17.0, 17.5)
    assert check.percentiles == ((50, 10, 10.5), (90, 30, 30.5), (99, 30, 30.5))
    assert check.report() == {
        "count": 100,
        "applied_mean_ms": 17.0,
        "client_mean_ms": 17.5,
        "percentiles": [(50, 10, 10.5), (90, 30, 30.5), (99, 30, 30.5)],
        "ok": True,
    }
    assert [percentile for percentile, _, _ in check.percentiles] == list(DELAY_PERCENTILES)
    assert check.summary() == (
        "delays p50/p90/p99 ms mock 10/30/30, client 10.5/30.5/30.5, mean overhead +0.50 ms"
    )


@pytest.mark.parametrize(
    "client_us",
    [
        # Ten answers the client measured below the delay the Mock applied: the overhead
        # can never be negative, so the 90th percentile cannot fall under the Mock's.
        latencies(500)[:-10] + [29_500] * 10,
        # A mean overhead larger than the absolute bound.
        latencies(6000),
        # Two slow answers push the 99th percentile beyond the tail bound of 20 ms.
        latencies(500)[:-2] + [30_000 + 25_000, 30_000 + 25_000],
    ],
)
def test_latency_below_the_delay_or_overhead_out_of_proportion_fails(client_us):
    assert check_delays(client_us, HISTOGRAM).ok is False


def test_overhead_may_grow_with_the_delay():
    # Five percent of a 2 s delay is 100 ms, far above the absolute bounds of 5 and 20 ms.
    long = [0] * 2001
    long[2000] = 10
    assert check_delays([2_000_000 + 90_000] * 10, long).ok is True
    # The same overhead on a 20 ms delay is out of proportion.
    short = [0] * 21
    short[20] = 10
    assert check_delays([20_000 + 90_000] * 10, short).ok is False


@pytest.mark.parametrize(
    ("client", "histogram"),
    [([], [0]), ([1], [2]), ([1], [True]), ([-1], [1]), ([3000], [2, -1]), ([1], [1] + [0] * 2001)],
)
def test_empty_or_inconsistent_delay_populations_are_not_a_measurement(client, histogram):
    with pytest.raises(ValueError, match="DELAY_SAMPLE_INVALID"):
        check_delays(client, histogram)
