"""Real-engine conformance against a fresh loopback-only Go Mock."""

import hashlib
import json
import os
import selectors
import subprocess
import threading
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from pts_platform.engines.models import SmokeSpec
from pts_platform.engines.smoke import VERSIONS, run_smoke
from pts_platform.engines.truth import http_totals

root = Path(__file__).resolve().parents[1]
run_root = root / ".local/poc" / ("engines-" + uuid.uuid4().hex)
run_root.mkdir(parents=True, mode=0o700)
opener = build_opener(ProxyHandler({}))
mock_log = open(run_root / "mock.stderr.log", "wb")
mock = subprocess.Popen(
    [str(root / ".local/bin/mock-http")], stdout=subprocess.PIPE, stderr=mock_log
)
selector = selectors.DefaultSelector()
selector.register(mock.stdout, selectors.EVENT_READ)
try:
    if not selector.select(timeout=5):
        raise RuntimeError("MOCK_START_TIMEOUT")
    line = mock.stdout.readline()
    origin = json.loads(line)["address"]
    records = []

    def truth(namespace):
        with opener.open(origin + "/__admin/stats?namespace=" + namespace, timeout=2) as response:
            return http_totals(json.load(response))

    for engine in ("k6", "locust"):
        executable = root / (".local/bin/k6" if engine == "k6" else ".venv/bin/locust")
        for case in ("success", "http_failure", "timeout", "cancel"):
            namespace = engine + "-" + case.replace("_", "-") + "-" + uuid.uuid4().hex[:8]
            endpoint = (
                "echo" if case == "success" else ("fail" if case == "http_failure" else "slow")
            )
            spec = SmokeSpec(
                engine=engine,
                url=origin + "/v1/" + endpoint + "?namespace=" + namespace,
                iterations=3 if case in {"success", "http_failure"} else 20,
                method="POST",
                body_json='{"probe":"quote\\" and newline\\n"}',
            )
            directory = run_root / (engine + "-" + case)
            event = threading.Event()
            cancel_confirmed = threading.Event()
            watcher = None
            if case == "cancel":

                def watch(ns=namespace, ready=cancel_confirmed, stop_event=event):
                    deadline = time.monotonic() + 8
                    while time.monotonic() < deadline:
                        if truth(ns)["received"] > 0:
                            ready.set()
                            stop_event.set()
                            return
                        time.sleep(0.025)
                    stop_event.set()

                watcher = threading.Thread(target=watch, daemon=True)
                watcher.start()
            result = run_smoke(
                spec,
                executable,
                directory,
                timeout_seconds=4 if case == "timeout" else 12,
                cancel_event=event if case == "cancel" else None,
            )
            if watcher is not None:
                watcher.join(timeout=1)
                if not cancel_confirmed.is_set():
                    raise RuntimeError("CANCEL_WITHOUT_ENGINE_TRAFFIC")
            time.sleep(0.1)
            counts = truth(namespace)
            expected = {
                "success": "COMPLETED",
                "http_failure": "FAILED",
                "timeout": "TIMED_OUT",
                "cancel": "CANCELED",
            }[case]
            if result.status != expected:
                raise RuntimeError(
                    f"{engine}/{case}: expected {expected}, got {result}; artifacts {directory}"
                )
            if case in {"success", "http_failure"}:
                expected_failures = 3 if case == "http_failure" else 0
                if (
                    result.requests != 3
                    or result.failed != expected_failures
                    or counts != {"received": 3, "completed": 3, "failed": expected_failures}
                ):
                    raise RuntimeError("ENGINE_GROUND_TRUTH_MISMATCH")
            else:
                if counts["received"] < 1:
                    raise RuntimeError("NO_ENGINE_TRAFFIC")
                time.sleep(0.2)
                if truth(namespace)["received"] != counts["received"]:
                    raise RuntimeError("TRAFFIC_AFTER_STOP")
            hashes = {
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in directory.iterdir()
                if p.is_file()
            }
            records.append(
                dict(case=case, result=asdict(result), ground_truth=counts, artifacts_sha256=hashes)
            )
            print(engine, case, result.status, "truth=" + json.dumps(counts), flush=True)
    report = dict(
        profile="cloud-local-fixture",
        platform=os.uname().sysname + "-" + os.uname().machine,
        engine_versions=VERSIONS,
        dependency_lock_sha256=hashlib.sha256((root / "uv.lock").read_bytes()).hexdigest(),
        mock_binary_sha256=hashlib.sha256((root / ".local/bin/mock-http").read_bytes()).hexdigest(),
        tool_lock_sha256=hashlib.sha256(
            (root / "engines/tools.lock.json").read_bytes()
        ).hexdigest(),
        cases=records,
        limitations=[
            "not capacity/RPS/TPS certification",
            "not Mac M4 or Scale POC",
            "not production Runner/telemetry schema",
        ],
    )
    (run_root / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print("REPORT=" + str(run_root / "report.json"))
finally:
    selector.close()
    mock.terminate()
    try:
        mock.wait(timeout=3)
    except subprocess.TimeoutExpired:
        mock.kill()
        mock.wait(timeout=2)
    mock.stdout.close()
    mock_log.close()
