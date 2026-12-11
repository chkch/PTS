"""Trusted finite loopback conformance only; no production authorization or leases."""

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .compiler import compile_smoke, validate_summary
from .models import SmokeSpec
from .process import run_process

VERSIONS = {"k6": "2.4.0", "locust": "2.48.0"}


@dataclass(frozen=True)
class SmokeResult:
    engine: str
    status: str
    exit_code: int
    requests: int | None
    failed: int | None
    error_code: str | None
    duration_seconds: float


def verify_engine(engine, executable):
    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ}
    try:
        result = subprocess.run(
            [str(executable), "version" if engine == "k6" else "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            env=env,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("ENGINE_BINARY_UNAVAILABLE") from None
    text = result.stdout + result.stderr
    pattern = rf"\b{engine} v?{re.escape(VERSIONS[engine])}\b"
    if result.returncode != 0 or re.search(pattern, text) is None:
        raise ValueError("ENGINE_VERSION_MISMATCH")


def run_smoke(
    spec: SmokeSpec,
    executable,
    workdir,
    timeout_seconds=10,
    cancel_event=None,
) -> SmokeResult:
    workdir = Path(workdir).resolve()
    if workdir.exists():
        raise ValueError("RUN_DIRECTORY_EXISTS")
    executable = Path(executable).resolve()
    verify_engine(spec.engine, executable)
    workdir.mkdir(parents=True, mode=0o700)
    artifact = compile_smoke(spec)
    script = workdir / artifact.filename
    script.write_text(artifact.source)
    script.chmod(0o600)
    if spec.engine == "k6":
        (workdir / "k6-config.json").write_text("{}")
        command = (
            str(executable),
            "run",
            "--quiet",
            "--no-color",
            "--config",
            "k6-config.json",
            artifact.filename,
        )
    else:
        (workdir / "locust.conf").write_text("")
        command = (
            str(executable),
            "-f",
            artifact.filename,
            "--config",
            "locust.conf",
            "--headless",
            "-u",
            "1",
            "-r",
            "1",
            "--run-time",
            "30s",
            "--stop-timeout",
            "1",
            "--only-summary",
            "--exit-code-on-error",
            "1",
            "--loglevel",
            "WARNING",
        )
    outcome = run_process(command, workdir, timeout_seconds, cancel_event)
    if outcome.status != "EXITED":
        status = outcome.status if outcome.status in {"TIMED_OUT", "CANCELED"} else "FAILED"
        return SmokeResult(
            spec.engine,
            status,
            outcome.returncode,
            None,
            None,
            outcome.status,
            outcome.duration_seconds,
        )
    summary = workdir / "result.json"
    if not summary.is_file():
        values = dict(status="FAILED", error_code="SUMMARY_MISSING", requests=None, failed=None)
    elif summary.stat().st_size > 65536:
        values = dict(status="FAILED", error_code="METRICS_INCOMPLETE", requests=None, failed=None)
    else:
        try:
            values = validate_summary(
                summary.read_text(), spec.engine, spec.iterations, outcome.returncode
            )
        except UnicodeError:
            values = dict(
                status="FAILED", error_code="METRICS_INCOMPLETE", requests=None, failed=None
            )
    return SmokeResult(
        engine=spec.engine,
        exit_code=outcome.returncode,
        duration_seconds=outcome.duration_seconds,
        **values,
    )
