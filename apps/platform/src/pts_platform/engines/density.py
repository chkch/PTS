"""Linux-only, loopback density experiments; never a production admission model."""

import os
import resource
import threading
import time
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, StrictInt, model_validator

from .ws import WsSpec

MIB = 1024**2


class WsDensitySpec(WsSpec):
    """Separate exploratory limits; WsSpec and trusted resource admission stay unchanged."""

    connections: Annotated[StrictInt, Field(ge=1000, le=10000)]
    connect_rate_per_s: Annotated[StrictInt, Field(ge=500, le=2000)] = 1000
    rate_msg_s: Annotated[StrictInt, Field(ge=100, le=1000)] = 1000
    duration_seconds: Annotated[StrictInt, Field(ge=45, le=90)] = 45
    heartbeat_seconds: Literal[20] = 20
    max_reconnects: Literal[0] = 0

    @model_validator(mode="after")
    def density_stages_only(self):
        if self.connections not in (1000, 5000, 10000) or self.connect_rate_per_s not in (
            500,
            1000,
            2000,
        ):
            raise ValueError("DENSITY_STAGE_INVALID")
        if any(self.faults.model_dump().values()):
            raise ValueError("DENSITY_FAULTS_NOT_SUPPORTED")
        return self


def capacity_reason(capacity: dict, connections: int) -> str | None:
    """Preserve 512 FDs/ports and conservative per-VU memory before spawning k6."""
    if capacity["fd_soft"] < connections + 512:
        return "FD_HEADROOM"
    if capacity["ephemeral_free"] < connections + 512:
        return "PORT_HEADROOM"
    estimate = connections * 512 * 1024 + 256 * MIB
    if capacity["memory_current_bytes"] + estimate >= capacity["memory_budget_bytes"]:
        return "MEMORY_HEADROOM"
    return None


def density_reason(evidence: dict, connections: int) -> str | None:
    if evidence["abort_reason"]:
        return evidence["abort_reason"]
    if (
        evidence["sample_count"] < 2
        or evidence["peak_engine_fd"] <= 0
        or evidence["peak_engine_rss_bytes"] <= 0
    ):
        return "RESOURCE_EVIDENCE_MISSING"
    if evidence["peak_active_connections"] != connections:
        return "CONCURRENCY_NOT_OBSERVED"
    return None


def _number(path: Path, fallback: int) -> int:
    value = path.read_text().strip()
    return fallback if value == "max" else int(value)


def host_capacity(proc=Path("/proc"), cgroup=Path("/sys/fs/cgroup")) -> dict:
    """Effective cgroup-v2 capacity, without changing OS limits or tuning the host."""
    meminfo = dict(line.split(":", 1) for line in (proc / "meminfo").read_text().splitlines())
    host_memory = int(meminfo["MemTotal"].split()[0]) * 1024
    limit = min(host_memory, _number(cgroup / "memory.max", host_memory))
    memory = int((cgroup / "memory.current").read_text())
    quota, period = (cgroup / "cpu.max").read_text().split()
    affinity = len(os.sched_getaffinity(0))
    cpus = affinity if quota == "max" else min(affinity, int(quota) / int(period))
    first, last = map(int, (proc / "sys/net/ipv4/ip_local_port_range").read_text().split())
    # Count occupied local ephemeral ports, including TIME_WAIT, conservatively once.
    ports = {
        int(line.split()[1].split(":")[1], 16)
        for line in (proc / "net/tcp").read_text().splitlines()[1:]
    }
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    return {
        "cpu_quota": cpus,
        "cpu_affinity_count": affinity,
        "fd_soft": soft,
        "fd_hard": hard,
        "memory_limit_bytes": limit,
        "memory_current_bytes": memory,
        "memory_budget_bytes": limit * 3 // 4,
        "ephemeral_range": [first, last],
        "ephemeral_free": last - first + 1 - sum(first <= port <= last for port in ports),
        "cgroup": str(cgroup),
    }


def process_resources(pid: int, proc=Path("/proc")) -> dict:
    status = dict(
        line.split(":", 1) for line in (proc / str(pid) / "status").read_text().splitlines()
    )
    if "VmRSS" not in status:
        raise ProcessLookupError(pid)  # Zombie/exiting children no longer own resident memory.
    return {
        "pid": pid,
        "fd": len(list((proc / str(pid) / "fd").iterdir())),
        "rss_bytes": int(status["VmRSS"].split()[0]) * 1024,
    }


def _children() -> set[int]:
    # Popen from another thread belongs to that thread's task, not necessarily the leader.
    children = set()
    for task in Path("/proc/self/task").iterdir():
        try:
            children.update(map(int, (task / "children").read_text().split()))
        except FileNotFoundError:
            pass
    if not children:
        # task/*/children is absent on kernels without CONFIG_CHECKPOINT_RESTORE.
        parent = os.getpid()
        for directory in Path("/proc").iterdir():
            if not directory.name.isdigit():
                continue
            try:
                # The comm field can contain spaces and parentheses; the final ')' ends it.
                fields = (directory / "stat").read_text().rsplit(")", 1)[1].split()
                if int(fields[1]) == parent:
                    children.add(int(directory.name))
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
    return children


def _cpu_stat(cgroup: Path) -> dict:
    return {
        name: int(value)
        for name, value in (line.split() for line in (cgroup / "cpu.stat").read_text().splitlines())
    }


class DensitySampler:
    """Observe only this invocation's k6, stop it on evidence loss or shared memory pressure."""

    def __init__(self, executable, workdir, capacity, active_connections, *, connections=None):
        self.executable = Path(executable).resolve()
        self.workdir = Path(workdir).resolve()
        self.capacity = capacity
        self.active_connections = active_connections
        self.connections = connections
        self.busy_seconds = 0.0
        self.cancel = threading.Event()
        self.done = threading.Event()
        self.samples = []
        self.abort_reason = None
        self.cgroup = Path(capacity["cgroup"])
        self.cpu_before = _cpu_stat(self.cgroup)
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _sample(self):
        memory = int((self.cgroup / "memory.current").read_text())
        engines = []
        for pid in _children():
            try:
                directory = Path("/proc") / str(pid)
                if (directory / "exe").resolve() == self.executable and (
                    directory / "cwd"
                ).resolve() == self.workdir:
                    engines.append(process_resources(pid))
            except (FileNotFoundError, ProcessLookupError):
                continue  # A normally reaped child is not a sampling failure.
        sample = {
            "monotonic_seconds": time.monotonic(),
            "memory_current_bytes": memory,
            "cpu_usage_usec": _cpu_stat(self.cgroup)["usage_usec"],
            "active_connections": self.active_connections(),
            "engines": engines,
        }
        if self.samples and self.connections is not None:
            previous = self.samples[-1]
            seconds = sample["monotonic_seconds"] - previous["monotonic_seconds"]
            full = (
                previous["active_connections"] == sample["active_connections"] == self.connections
            )
            used = (sample["cpu_usage_usec"] - previous["cpu_usage_usec"]) / 1_000_000
            if full and seconds > 0 and used >= 0.9 * seconds * self.capacity["cpu_quota"]:
                self.busy_seconds += seconds
            else:
                self.busy_seconds = 0.0
        self.samples.append(sample)
        if memory >= self.capacity["memory_budget_bytes"]:
            self.abort_reason = "MEMORY_BUDGET"
            self.cancel.set()
        elif self.busy_seconds >= 5:
            self.abort_reason = "CPU_SATURATION"
            self.cancel.set()

    def _run(self):
        while not self.done.is_set():
            try:
                self._sample()
            except Exception:
                self.abort_reason = "RESOURCE_SAMPLING_FAILED"
                self.cancel.set()
            if self.cancel.is_set():
                return
            self.done.wait(0.5)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.done.set()
        self.thread.join(timeout=5)
        if self.thread.is_alive():
            self.abort_reason = "RESOURCE_SAMPLING_FAILED"
            self.cancel.set()

    def report(self) -> dict:
        engines = [engine for sample in self.samples for engine in sample["engines"]]
        after = _cpu_stat(self.cgroup)
        return {
            "sample_count": len(self.samples),
            "peak_active_connections": max(
                (sample["active_connections"] for sample in self.samples), default=0
            ),
            "peak_engine_fd": max((engine["fd"] for engine in engines), default=0),
            "peak_engine_rss_bytes": max((engine["rss_bytes"] for engine in engines), default=0),
            "peak_cgroup_memory_bytes": max(
                (sample["memory_current_bytes"] for sample in self.samples), default=0
            ),
            "cgroup_cpu_delta": {key: after[key] - self.cpu_before[key] for key in after},
            "abort_reason": self.abort_reason,
            "samples": self.samples,
        }
