"""Behavioral process contract: timeout/cancel/output cap and descendant stop."""

import os
import sys
import threading
import time

from pts_platform.engines.process import run_process


def command(source, *args):
    return (sys.executable, "-c", source, *map(str, args))


def test_resource_measurement_belongs_to_this_invocation(tmp_path, monkeypatch):
    # Observe what the OS reported for this PID, independently of older or concurrent runs.
    wait4 = os.wait4
    reaped = []

    def observe(pid, flags):
        child, status, usage = wait4(pid, flags)
        if child:
            reaped.append((child, usage))
        return child, status, usage

    monkeypatch.setattr(os, "wait4", observe)
    for size in (16 * 1024 * 1024, 1):
        result = run_process(
            command(f"import os; a = bytearray({size}); print(os.getpid())"), tmp_path, 5
        )
        pid, usage = reaped.pop()
        assert pid == int((tmp_path / "stdout.log").read_text())
        assert result.max_rss_bytes == usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)
        assert result.cpu_seconds == usage.ru_utime + usage.ru_stime
        assert not reaped


def test_process_exit_preserves_bounded_output_and_scrubs_unrelated_env(tmp_path, monkeypatch):
    monkeypatch.setenv("PTS_PARENT_SECRET", "must-not-inherit")
    result = run_process(
        command(
            'import os,sys; print(os.environ.get("PTS_PARENT_SECRET","absent"));'
            'print("err",file=sys.stderr)'
        ),
        tmp_path,
        3,
    )
    assert result.status == "EXITED" and result.returncode == 0
    assert (tmp_path / "stdout.log").read_text().strip() == "absent"
    assert (tmp_path / "stderr.log").read_text().strip() == "err"


def test_process_timeout_reaps_process(tmp_path):
    start = time.monotonic()
    result = run_process(command("import time; time.sleep(10)"), tmp_path, 0.15)
    assert result.status == "TIMED_OUT" and result.returncode != 0
    assert result.max_rss_bytes > 0
    assert time.monotonic() - start < 3


def test_process_cancel_is_distinct_from_engine_failure(tmp_path):
    event = threading.Event()
    timer = threading.Timer(0.1, event.set)
    timer.start()
    try:
        result = run_process(command("import time; time.sleep(10)"), tmp_path, 5, event)
    finally:
        timer.cancel()
    assert result.status == "CANCELED"


def test_process_output_budget_stops_noisy_child(tmp_path):
    result = run_process(
        command(
            'import sys,time; sys.stdout.write("x"*200000); sys.stdout.flush(); time.sleep(10)'
        ),
        tmp_path,
        3,
        max_output_bytes=4096,
    )
    assert result.status == "OUTPUT_LIMIT"
    assert sum((tmp_path / name).stat().st_size for name in ["stdout.log", "stderr.log"]) <= 4096


def test_process_timeout_stops_term_ignoring_descendant(tmp_path):
    marker = tmp_path / "heartbeat"
    child = """import signal,sys,time
from pathlib import Path
signal.signal(signal.SIGTERM,signal.SIG_IGN)
p=Path(sys.argv[1])
n=0
while True:
    n+=1
    p.write_text(str(n))
    time.sleep(.03)
"""
    parent = """import subprocess,sys,time
subprocess.Popen([sys.executable,"-c",sys.argv[1],sys.argv[2]])
time.sleep(10)
"""
    result = run_process(command(parent, child, marker), tmp_path, 0.5)
    assert result.status == "TIMED_OUT"
    assert marker.exists()
    first = marker.read_text()
    time.sleep(0.15)
    assert marker.read_text() == first


def test_process_can_discard_sensitive_child_output_while_enforcing_limit(tmp_path):
    result = run_process(command('print("private-value")'), tmp_path, 3, discard_output=True)
    assert result.status == "EXITED"
    assert (tmp_path / "stdout.log").read_bytes() == b""
    noisy = run_process(
        command('print("x"*200000)'),
        tmp_path / "noisy",
        3,
        max_output_bytes=4096,
        discard_output=True,
    )
    assert noisy.status == "OUTPUT_LIMIT"
    assert (tmp_path / "noisy/stdout.log").read_bytes() == b""
