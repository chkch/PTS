"""S03 exploratory Linux density ladder against a fresh, co-located loopback Mock."""

import argparse
import hashlib
import json
import math
import platform
import subprocess
import uuid
from datetime import UTC, datetime

from engine_gate import K6, ROOT, mock_counts, mock_session
from pts_platform.engines.density import (
    DensitySampler,
    WsDensitySpec,
    capacity_reason,
    density_reason,
    host_capacity,
)
from pts_platform.engines.load import steady_window
from pts_platform.engines.ws import judge_ws, run_ws
from pts_platform.metrics import Recorder


def stages(value):
    try:
        values = tuple(map(int, value.split(",")))
    except ValueError as error:
        raise argparse.ArgumentTypeError("Use 1000,5000,10000 in increasing order") from error
    if (
        not values
        or any(value not in (1000, 5000, 10000) for value in values)
        or values != tuple(sorted(set(values)))
    ):
        raise argparse.ArgumentTypeError("Use 1000,5000,10000 in increasing order")
    return values


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def source_manifest():
    # Include new, untracked source too; git diff HEAD alone does not capture it.
    paths = {ROOT / name for name in ("Makefile", "pyproject.toml", "uv.lock")}
    for directory in ("apps/platform/src", "scripts", "poc/mock-services/ws"):
        paths.update(
            path
            for path in (ROOT / directory).rglob("*")
            if path.suffix in (".py", ".go", ".mod", ".sum")
        )
    paths.update(ROOT / ".local/bin" / name for name in ("k6", "mock-ws"))
    return {str(path.relative_to(ROOT)): digest(path) for path in sorted(paths) if path.is_file()}


def run_one(root, connections, secure, args, repetition):
    name = f"{connections}-{'tls' if secure else 'plain'}-{repetition}"
    directory = root / name
    directory.mkdir(mode=0o700)
    record = {
        "name": name,
        "connections": connections,
        "tls": secure,
        "repetition": repetition,
        "verdict": "INCONCLUSIVE",
        "reason": "NOT_STARTED",
    }
    sampler = None
    try:
        host = host_capacity()
        record["capacity_before"] = host
        if reason := capacity_reason(host, connections):
            record["reason"] = reason
            return record
        with mock_session(directory, "mock-ws", secure=secure) as (origin, opener, ca_pem):
            namespace = "density-" + uuid.uuid4().hex[:16]
            spec = WsDensitySpec(
                url=origin.replace("https://", "wss://").replace("http://", "ws://")
                + f"/v1/ws?namespace={namespace}",
                namespace=namespace,
                connections=connections,
                connect_rate_per_s=args.connect_rate,
                rate_msg_s=args.message_rate,
                duration_seconds=args.duration,
            )
            record["spec"] = spec.model_dump()

            def active_connections():
                with opener.open(origin + "/__admin/stats?namespace=" + namespace, timeout=2) as r:
                    counts = json.load(r)["connections"]
                return counts["accepted"] - counts["closed"]

            workdir = directory / "k6"
            with DensitySampler(
                K6, workdir, host, active_connections, connections=connections
            ) as sampler:
                result = run_ws(
                    spec,
                    K6,
                    workdir,
                    Recorder(
                        project_id="density",
                        run_id=name,
                        workload_id="ws",
                        shard_id="s",
                        attempt=1,
                    ),
                    ca_pem=ca_pem,
                    cancel_event=sampler.cancel,
                )
            record["engine"] = {
                "status": result.status,
                "error": result.error,
                "exit_code": result.exit_code,
                "wall_seconds": result.wall_seconds,
                "cpu_seconds": result.cpu_seconds,
                "max_rss_bytes": result.max_rss_bytes,
            }
            evidence = sampler.report()
            (directory / "resources.json").write_text(json.dumps(evidence, indent=2) + "\n")
            record["resources"] = {
                key: value for key, value in evidence.items() if key != "samples"
            }
            truth = mock_counts(opener, origin, namespace, websocket=True)
            record["mock_truth"] = truth
            if result.run is None:
                record["reason"] = evidence["abort_reason"] or result.error or result.status
                return record
            run = result.run
            window = steady_window(run.batches, warmup_seconds=5 + math.ceil(spec.ramp_seconds))
            rate = window.rps if window.seconds >= 10 else None
            verdict = judge_ws(spec, run, truth, steady_rps=rate)
            record.update(
                verdict=verdict.verdict,
                reason=verdict.reason,
                steady_msg_s=rate,
                steady_seconds=window.seconds,
                client={
                    "ready": run.stats.ready,
                    "sent": run.metrics.sent,
                    "acks": run.stats.acks,
                    "pings": run.stats.pings,
                    "pongs": run.stats.pongs,
                    "connect_failed": run.stats.connect_failed,
                    "timeouts": run.stats.timeouts,
                },
            )
            if reason := density_reason(evidence, connections):
                record.update(verdict="INCONCLUSIVE", reason=reason)
            elif verdict.verdict == "PASS" and run.stats.pings < 2 * connections:
                record.update(verdict="FAIL", reason="HEARTBEAT_COVERAGE")
    except Exception as error:
        # Record a fixed error category; no response bodies, environment or credentials.
        record.update(
            verdict="INCONCLUSIVE", reason="EXECUTION_ERROR", error_type=type(error).__name__
        )
    finally:
        if sampler is not None and "resources" not in record:
            try:
                evidence = sampler.report()
                (directory / "resources.json").write_text(json.dumps(evidence, indent=2) + "\n")
                record["resources"] = {
                    key: value for key, value in evidence.items() if key != "samples"
                }
            except OSError:
                record.update(verdict="INCONCLUSIVE", reason="RESOURCE_SAMPLING_FAILED")
        (directory / "record.json").write_text(json.dumps(record, indent=2) + "\n")
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--connections", type=stages, default=stages("1000,5000,10000"))
    parser.add_argument("--connect-rate", type=int, choices=(500, 1000, 2000), default=1000)
    parser.add_argument(
        "--message-rate", type=int, choices=range(100, 1001), metavar="100..1000", default=1000
    )
    parser.add_argument("--duration", type=int, choices=range(45, 91), metavar="45..90", default=45)
    parser.add_argument("--repeats", type=int, choices=(1, 2, 3), default=3)
    parser.add_argument("--tls", choices=("plain", "tls", "both"), default="both")
    args = parser.parse_args()
    if platform.system() != "Linux":
        parser.error("Linux with readable /proc and cgroup v2 is required")
    root = ROOT / ".local/poc" / ("ws-density-" + uuid.uuid4().hex)
    root.mkdir(parents=True, mode=0o700)
    variants = {"plain": (False,), "tls": (True,), "both": (False, True)}[args.tls]
    report = {
        "profile": "linux-density-loopback-s03-exploratory",
        "scale_certified": False,
        "s03_complete": False,
        "created_at": datetime.now(UTC).isoformat(),
        "platform": f"{platform.system()}-{platform.machine()}",
        "git_revision": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip(),
        "source_diff_sha256": hashlib.sha256(
            subprocess.check_output(["git", "diff", "HEAD"], cwd=ROOT)
        ).hexdigest(),
        "requested": vars(args),
        "records": [],
        "passed": False,
        "limitations": [
            "Mock and engine share one Linux kernel and cgroup; no independent Scale hosts",
            "Observed FD/RSS/concurrency peaks are 0.5s samples, not exact high-water marks",
            "Port occupancy is a conservative IPv4 snapshot, not a NAT capacity claim",
            "Only three successful repeats establish repeatability of a selected configuration",
            "S03 requires all stages, connection rates, TLS and independently deployed targets",
        ],
    }
    try:
        (root / "source-manifest.json").write_text(json.dumps(source_manifest(), indent=2) + "\n")
        report["engine"] = subprocess.check_output([K6, "version"], text=True, timeout=10).strip()
        for connections in args.connections:
            for secure in variants:
                for repetition in range(1, args.repeats + 1):
                    record = run_one(root, connections, secure, args, repetition)
                    report["records"].append(record)
                    print(
                        f"{record['name']}: {record['verdict']} {record['reason'] or ''}",
                        flush=True,
                    )
                    if record["verdict"] != "PASS":
                        return 1
        report["passed"] = True
        return 0
    except Exception as error:
        report["error_type"] = type(error).__name__
        return 1
    finally:
        (root / "report.json").write_text(json.dumps(report, indent=2) + "\n")
        hashes = {
            str(path.relative_to(root)): digest(path)
            for path in sorted(root.rglob("*"))
            if path.is_file()
        }
        (root / "SHA256SUMS").write_text(
            "".join(f"{value}  {name}\n" for name, value in hashes.items())
        )
        print("REPORT=" + str(root / "report.json"), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
