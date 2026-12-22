"""Checks shared by the local gates for independent Mock observations."""

from pts_platform.metrics.contract import MAX_UINT64


def valid_counts(data, *keys: str) -> bool:
    """Every required counter must be present, integral and nonnegative."""
    return isinstance(data, dict) and all(
        type(data.get(key)) is int and 0 <= data[key] <= MAX_UINT64 for key in keys
    )


def http_totals(stats: dict) -> dict[str, int]:
    """The original smoke contract, independent of additional load and TLS diagnostics."""
    keys = ("received", "completed", "failed")
    if not valid_counts(stats, *keys):
        raise ValueError("MOCK_COUNT_MISMATCH")
    return {key: stats[key] for key in keys}
