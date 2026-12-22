"""POSIX-only process groups and bounded logs for trusted local smoke scripts."""

import os
import selectors
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .tls import AUTHORITY_ENV

# Smoke scripts finish within seconds; fixed-rate stages may last up to two minutes.
MAX_PROCESS_SECONDS = 180


@dataclass(frozen=True)
class ProcessResult:
    status: str
    returncode: int
    duration_seconds: float
    cpu_seconds: float
    max_rss_bytes: int


def _reap(process):
    # Popen.poll()/wait() discard the per-child usage. RUSAGE_CHILDREN would attribute
    # the largest previous stage's memory high-water mark to every smaller stage.
    pid, status, usage = os.wait4(process.pid, os.WNOHANG)
    if pid:
        process.returncode = os.waitstatus_to_exitcode(status)
        return usage
    return None


def _stop_group(process, usage):
    # Also signal descendants whose parent has already exited or which ignored TERM.
    for sig, grace in ((signal.SIGTERM, 0.5), (signal.SIGKILL, 2)):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + grace
        while usage is None and time.monotonic() < deadline:
            usage = _reap(process)
            if usage is None:
                time.sleep(0.01)
    if usage is None:
        raise subprocess.TimeoutExpired(process.args, 2)
    return usage


def run_process(
    command,
    workdir,
    timeout_seconds,
    cancel_event=None,
    max_output_bytes=65536,
    discard_output=False,
    extra_env=None,
):
    extra_env = {} if extra_env is None else extra_env
    if (
        os.name != "posix"
        or type(timeout_seconds) not in {int, float}
        or not 0 < timeout_seconds <= MAX_PROCESS_SECONDS
        or type(max_output_bytes) is not int
        or not 0 < max_output_bytes <= 1048576
        or type(discard_output) is not bool
        or type(extra_env) is not dict
        or any(
            type(key) is not str or type(item) is not str or AUTHORITY_ENV.get(key) != item
            for key, item in extra_env.items()
        )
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
    # What a run adds on top, such as the authority a TLS Mock is verified with.
    env.update(extra_env)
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
        usage = None
        selector = selectors.DefaultSelector()
        try:
            selector.register(process.stdout, selectors.EVENT_READ, outputs["stdout"])
            selector.register(process.stderr, selectors.EVENT_READ, outputs["stderr"])
            while (usage := _reap(process)) is None:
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
            usage = _stop_group(process, usage)
            for name, stream in [("stdout", process.stdout), ("stderr", process.stderr)]:
                remainder = stream.read(max_output_bytes - total + 1)
                if len(remainder) > max_output_bytes - total:
                    if status == "EXITED":
                        status = "OUTPUT_LIMIT"
                if not discard_output:
                    outputs[name].write(remainder[: max_output_bytes - total])
                total += min(len(remainder), max_output_bytes - total)
                stream.close()
        return ProcessResult(
            status,
            process.returncode,
            time.monotonic() - start,
            usage.ru_utime + usage.ru_stime,
            # macOS reports bytes, Linux reports KiB.
            usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024),
        )
    finally:
        for output in outputs.values():
            output.close()
