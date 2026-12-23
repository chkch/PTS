"""Density experiments retain local quotas and fail closed on capacity/evidence gaps."""

import os
import platform
import subprocess
import sys

import pytest
from pts_platform.engines import density
from pts_platform.engines.density import (
    DensitySampler,
    WsDensitySpec,
    capacity_reason,
    density_reason,
    host_capacity,
    process_resources,
)
from pts_platform.engines.ws import WsSpec, compile_ws

URL = "ws://127.0.0.1:19001/v1/ws?namespace=density"


def settings(**changes):
    return (
        dict(
            url=URL,
            namespace="density",
            connections=1000,
            connect_rate_per_s=500,
            rate_msg_s=1000,
            duration_seconds=45,
        )
        | changes
    )


@pytest.mark.parametrize("connections", [1000, 5000, 10000])
@pytest.mark.parametrize("rate", [500, 1000, 2000])
def test_density_compiles_exact_capacity_without_changing_local_quota(connections, rate):
    spec = WsDensitySpec(**settings(connections=connections, connect_rate_per_s=rate))
    assert f"vus:{connections}," in compile_ws(spec).source
    assert spec.heartbeat_seconds == 20 and spec.max_reconnects == 0
    if connections > 1000:
        with pytest.raises(ValueError):
            WsSpec(**settings(connections=connections))


@pytest.mark.parametrize(
    "changes",
    [
        {"connections": 1001},
        {"connections": True},
        {"connections": 10001},
        {"connect_rate_per_s": 0},
        {"connect_rate_per_s": 2001},
        {"duration_seconds": 44},
        {"duration_seconds": 91},
        {"heartbeat_seconds": 10},
        {"max_reconnects": 1},
        {"rate_msg_s": 99},
        {"url": "ws://example.com/v1/ws?namespace=density"},
        {"namespace": "other"},
    ],
)
def test_invalid_density_rejected_before_launch(changes):
    with pytest.raises(ValueError):
        WsDensitySpec(**settings(**changes))


def capacity(**changes):
    return (
        dict(
            fd_soft=16384,
            ephemeral_free=28000,
            memory_limit_bytes=8 * 1024**3,
            memory_current_bytes=512 * 1024**2,
            memory_budget_bytes=6 * 1024**3,
        )
        | changes
    )


def test_capacity_headroom_and_explicit_refusal():
    assert capacity_reason(capacity(), 10000) is None
    assert capacity_reason(capacity(fd_soft=10000), 10000) == "FD_HEADROOM"
    assert capacity_reason(capacity(ephemeral_free=10000), 10000) == "PORT_HEADROOM"
    assert capacity_reason(capacity(memory_current_bytes=6 * 1024**3), 1000) == "MEMORY_HEADROOM"


def evidence(**changes):
    return (
        dict(
            sample_count=20,
            peak_active_connections=1000,
            peak_engine_fd=1010,
            peak_engine_rss_bytes=200000000,
            abort_reason=None,
        )
        | changes
    )


def test_density_needs_actual_concurrency_and_resource_evidence():
    assert density_reason(evidence(), 1000) is None
    assert density_reason(evidence(peak_active_connections=999), 1000) == "CONCURRENCY_NOT_OBSERVED"
    assert density_reason(evidence(sample_count=0), 1000) == "RESOURCE_EVIDENCE_MISSING"
    assert density_reason(evidence(peak_engine_fd=0), 1000) == "RESOURCE_EVIDENCE_MISSING"
    assert density_reason(evidence(abort_reason="MEMORY_BUDGET"), 1000) == "MEMORY_BUDGET"


def cgroup(tmp_path, memory=1024):
    directory = tmp_path / "cgroup"
    directory.mkdir()
    (directory / "memory.current").write_text(str(memory))
    (directory / "memory.max").write_text("8589934592")
    (directory / "cpu.max").write_text("100000 200000")
    (directory / "cpu.stat").write_text("usage_usec 100\nnr_throttled 2\nthrottled_usec 50\n")
    return directory


def test_host_capacity_uses_container_limits_and_accounts_for_time_wait(tmp_path, monkeypatch):
    monkeypatch.setattr(density.os, "sched_getaffinity", lambda _: {0, 1, 2, 3}, raising=False)
    proc = tmp_path / "proc"
    (proc / "net").mkdir(parents=True)
    (proc / "sys/net/ipv4").mkdir(parents=True)
    (proc / "sys/net/ipv4/ip_local_port_range").write_text("32768 60999")
    (proc / "meminfo").write_text("MemTotal: 16777216 kB\n")
    (proc / "net/tcp").write_text(
        "header\n0: 0100007F:8000 0100007F:9000 06\n1: 0100007F:8000 0100007F:9001 01\n"
    )
    host = host_capacity(proc, cgroup(tmp_path))
    assert host["cpu_quota"] == 0.5
    assert host["memory_limit_bytes"] == 8 * 1024**3
    assert host["memory_budget_bytes"] == 6 * 1024**3
    assert host["ephemeral_free"] == 28231


@pytest.mark.skipif(platform.system() != "Linux", reason="Linux /proc evidence")
def test_live_process_resources_include_real_rss_and_descriptors():
    snapshot = process_resources(os.getpid())
    assert snapshot["pid"] == os.getpid()
    assert snapshot["rss_bytes"] > 0 and snapshot["fd"] > 0


@pytest.mark.skipif(platform.system() != "Linux", reason="Linux /proc child discovery")
def test_child_discovery_supports_kernels_without_task_children():
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])
    try:
        assert process.pid in density._children()
    finally:
        process.terminate()
        process.wait(timeout=3)


def test_sampler_cancels_before_memory_exhaustion_and_keeps_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(density, "_children", set)
    directory = cgroup(tmp_path, memory=2048)
    host = capacity(cgroup=str(directory), memory_budget_bytes=2048)
    with DensitySampler("/does-not-exist", tmp_path, host, lambda: 10) as sampler:
        assert sampler.cancel.wait(timeout=2)
    result = sampler.report()
    assert result["abort_reason"] == "MEMORY_BUDGET"
    assert result["peak_cgroup_memory_bytes"] == 2048
    assert result["peak_active_connections"] == 10
    assert result["cgroup_cpu_delta"]["nr_throttled"] == 0


def test_sampler_failure_cancels_and_cannot_produce_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(density, "_children", set)
    directory = cgroup(tmp_path)

    def failed_probe():
        raise TimeoutError("Mock unavailable")

    host = capacity(cgroup=str(directory))
    with DensitySampler("/does-not-exist", tmp_path, host, failed_probe) as sampler:
        assert sampler.cancel.wait(timeout=2)
    assert density_reason(sampler.report(), 1000) == "RESOURCE_SAMPLING_FAILED"


def test_sustained_full_capacity_cpu_stops_but_startup_is_not_counted(tmp_path, monkeypatch):
    directory = cgroup(tmp_path)
    host = capacity(cgroup=str(directory), cpu_quota=1)
    active = [0]
    sampler = DensitySampler("/does-not-exist", tmp_path, host, lambda: active[0], connections=1000)
    clock = iter(range(20))
    monkeypatch.setattr(density.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(density, "_children", set)
    for second in range(6):
        (directory / "cpu.stat").write_text(f"usage_usec {second * 1000000}\n")
        sampler._sample()
    assert not sampler.cancel.is_set()  # Full CPU during initialization is recorded separately.
    active[0] = 1000
    for second in range(6, 12):
        (directory / "cpu.stat").write_text(f"usage_usec {second * 1000000}\n")
        sampler._sample()
    assert sampler.cancel.is_set() and sampler.abort_reason == "CPU_SATURATION"
