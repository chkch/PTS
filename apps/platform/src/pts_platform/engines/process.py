"""POSIX-only process groups and bounded logs for trusted local smoke scripts."""

import math
import os
import selectors
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ProcessResult:
    status: str
    returncode: int
    duration_seconds: float


def _stop_group(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=0.5)
    except subprocess.TimeoutExpired:
        pass
    # Also kill descendants whose parent has already exited or which ignored TERM.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=2)


def run_process(
    command,
    workdir,
    timeout_seconds,
    cancel_event=None,
    max_output_bytes=65536,
    discard_output=False,
):
    if (
        os.name != "posix"
        or type(timeout_seconds) not in {int, float}
        or not math.isfinite(timeout_seconds)
        or not 0 < timeout_seconds <= 30
        or type(max_output_bytes) is not int
        or not 0 < max_output_bytes <= 1048576
        or type(discard_output) is not bool
    ):
        raise ValueError("PROCESS_CONFIGURATION_INVALID")
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(workdir, 0o700)
    env = {
        key: os.environ[key]
        for key in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT")
        if key in os.environ
    }
    env.update(K6_NO_USAGE_REPORT="true", NO_PROXY="*")
    start = time.monotonic()
    status = "EXITED"
    total = 0
    outputs = {}
    try:
        for name in ("stdout", "stderr"):
            outputs[name] = open(workdir / f"{name}.log", "wb")
            os.chmod(workdir / f"{name}.log", 0o600)
        process = subprocess.Popen(
            command,
            cwd=workdir,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            umask=0o077,
        )
        selector = selectors.DefaultSelector()
        try:
            selector.register(process.stdout, selectors.EVENT_READ, outputs["stdout"])
            selector.register(process.stderr, selectors.EVENT_READ, outputs["stderr"])
            while process.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    status = "CANCELED"
                    break
                if time.monotonic() - start >= timeout_seconds:
                    status = "TIMED_OUT"
                    break
                for key, _ in selector.select(timeout=0.025):
                    chunk = os.read(key.fileobj.fileno(), 8192)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    remaining = max_output_bytes - total
                    if not discard_output:
                        key.data.write(chunk[:remaining])
                    total += min(len(chunk), remaining)
                    if len(chunk) > remaining:
                        status = "OUTPUT_LIMIT"
                        break
                if status == "OUTPUT_LIMIT":
                    break
        finally:
            selector.close()
            _stop_group(process)
            for name, stream in [("stdout", process.stdout), ("stderr", process.stderr)]:
                remainder = stream.read(max_output_bytes - total + 1)
                if len(remainder) > max_output_bytes - total:
                    if status == "EXITED":
                        status = "OUTPUT_LIMIT"
                if not discard_output:
                    outputs[name].write(remainder[: max_output_bytes - total])
                total += min(len(remainder), max_output_bytes - total)
                stream.close()
        return ProcessResult(status, process.returncode, time.monotonic() - start)
    finally:
        for output in outputs.values():
            output.close()
