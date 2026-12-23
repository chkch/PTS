"""Production Runner uploader preserves a queue through offline shutdown/restart."""

import hashlib
import json
import os
import sqlite3
import ssl
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import clickhouse_connect
import psycopg
import pytest
import test_published_http_jobs as job_tests
import test_runtime_access as access_tests
from pts_platform.ingest import IngestScope, TelemetryIngest
from pts_platform.leases import PostgresLeaseStore
from pts_platform.metrics.recorder import Recorder
from pts_platform.runner_gateway import create_server
from pts_platform.runner_spool import RunnerSpool
from pts_platform.telemetry_gateway import create_telemetry_server
from runner_deployment import eventually
from runner_tls import certificates
from test_runtime_access import bearer

jobs = job_tests.jobs
formal_runner_binary = job_tests.formal_runner_binary
runner_cli_binary = job_tests.runner_cli_binary
deployment = access_tests.deployment
pytestmark = pytest.mark.skipif(
    not os.getenv("PTS_TEST_CLICKHOUSE_DSN"), reason="Real ClickHouse required"
)


def test_runner_cli_replays_identical_batch_after_offline_restart(
    jobs, tmp_path, runner_cli_binary
):
    dsn, tokens, api, _, body, _ = jobs
    accepted = api.put("/api/v1/projects/p1/runs/upload-job", headers=bearer(tokens), json=body)
    assert accepted.status_code == 202
    root = tmp_path / "runtime-work"
    root.mkdir(mode=0o700)
    spool_path = root / "metrics.sqlite"
    now = datetime.now(UTC)
    recorder = Recorder(
        project_id="p1", run_id="upload-job", workload_id="http", shard_id="http", attempt=1
    )
    for _ in range(2):
        recorder.record_scheduled(now, "request")
        recorder.record_sent(now, "request")
        recorder.record_completed(now, "request", "success", 1234)
    batch = recorder.flush_before(now.replace(microsecond=0) + timedelta(seconds=1))
    RunnerSpool(spool_path).enqueue(batch)
    scope = IngestScope(project_id="p1", run_id="upload-job", workload_id="http")
    ch_dsn = os.environ["PTS_TEST_CLICKHOUSE_DSN"]
    name = "runner_" + uuid4().hex
    with clickhouse_connect.get_client(dsn=ch_dsn, autogenerate_session_id=False) as admin:
        admin.command(f"CREATE DATABASE {name}")
        try:
            url = urlsplit(ch_dsn)
            test_dsn = urlunsplit(url._replace(path="/" + name))
            with clickhouse_connect.get_client(dsn=test_dsn, autogenerate_session_id=False) as ch:
                ingest = TelemetryIngest(ch)
                ingest.initialize()
                ca, _, pairs = certificates(tmp_path)
                certificates_map = {
                    hashlib.sha256(
                        ssl.PEM_cert_to_DER_cert(pairs["n1"][1].decode())
                    ).hexdigest(): "n"
                }
                store = PostgresLeaseStore(dsn)
                control, control_port = create_server(
                    store,
                    "127.0.0.1:0",
                    server_key=pairs["server"][0],
                    server_chain=pairs["server"][1],
                    runner_ca=ca,
                    certificate_nodes=certificates_map,
                )
                telemetry, telemetry_port = create_telemetry_server(
                    store,
                    ingest,
                    "127.0.0.1:0",
                    server_key=pairs["server"][0],
                    server_chain=pairs["server"][1],
                    runner_ca=ca,
                    certificate_nodes=certificates_map,
                )
                config = tmp_path / "runner.json"
                config.write_text(
                    json.dumps(
                        {
                            "node_id": "n",
                            "node_name": "node",
                            "gateway": f"127.0.0.1:{control_port}",
                            "server_name": "localhost",
                            "server_ca": str(tmp_path / "gateway-ca.pem"),
                            "certificate": str(tmp_path / "n1.pem"),
                            "key": str(tmp_path / "n1.key"),
                            "root": str(root),
                            "supervisor": str(runner_cli_binary.with_name("lease-supervisor")),
                            "python": sys.executable,
                            "published_http": True,
                            "targets": {"http://example.test": ["127.0.0.1:80"]},
                            "telemetry_endpoint": f"127.0.0.1:{telemetry_port}",
                            "telemetry_server_name": "localhost",
                        }
                    )
                )

                def pending():
                    with sqlite3.connect(spool_path) as db:
                        return db.execute("SELECT count(*) FROM pending_batches").fetchone()[0]

                def count():
                    return ch.query("SELECT count(*) FROM perf_metric_batches").result_rows[0][0]

                def start():
                    return subprocess.Popen(
                        [str(runner_cli_binary), "--config", str(config)],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                    )

                def stop(runner):
                    runner.terminate()
                    output, _ = runner.communicate(timeout=12)
                    assert runner.returncode == 0, output
                    assert dsn not in output and "PRIVATE KEY" not in output

                def registered():
                    with psycopg.connect(dsn) as db:
                        return db.execute(
                            "SELECT 1 FROM runner_registrations WHERE node_id = 'n'"
                        ).fetchone()

                control.start()
                try:
                    with start() as runner:
                        try:
                            eventually("Runner online", registered, timeout=5)
                            time.sleep(1.2)
                            assert pending() == 1 and count() == 0
                            stop(runner)
                        finally:
                            if runner.poll() is None:
                                runner.kill()
                                runner.wait(timeout=3)
                    assert pending() == 1
                    telemetry.start()
                    with start() as runner:
                        try:
                            eventually(
                                "synchronous telemetry ACK removed queued batch",
                                lambda: pending() == 0,
                                timeout=10,
                            )
                            assert count() == 1
                            # Replay the same sealed key/content without executing traffic.
                            RunnerSpool(spool_path).enqueue(batch)
                            eventually("identical replay ACK", lambda: pending() == 0, timeout=10)
                            assert count() == 2
                            report = ingest.report(scope, expected_producers={("http", 1)})
                            assert report.sent == report.completed == report.success == 2
                            assert not report.incomplete
                            stop(runner)
                        finally:
                            if runner.poll() is None:
                                runner.kill()
                                runner.wait(timeout=3)
                finally:
                    control.stop(0).wait(timeout=3)
                    telemetry.stop(0).wait(timeout=3)
        finally:
            admin.command(f"DROP DATABASE IF EXISTS {name} SYNC")
