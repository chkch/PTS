"""Opt-in published HTTP jobs execute on the real supervised Go Runner."""

import hashlib
import json
import os
import ssl
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import psycopg
import pytest
import test_dataset_postgres as dataset_tests
import test_http_jobs as job_tests
import test_runtime_access as access_tests
from pts_platform.execution_authorization import ExecutionApproval
from pts_platform.http_spec.assets import HttpDraftVersionStore
from pts_platform.leases import PostgresLeaseStore
from pts_platform.leases.plan import PublishedDatasetExecutionPlan
from pts_platform.project_membership import PostgresProjectMembership, execution_member_roles
from pts_platform.runner_gateway import create_server
from pts_platform.version_storage import PostgresVersionRows, VersionTable
from runner_deployment import eventually
from runner_tls import certificates
from test_runtime_access import bearer

formal_runner_binary = dataset_tests.formal_runner_binary
jobs = job_tests.jobs
deployment = access_tests.deployment


@pytest.mark.parametrize(
    "mode",
    ["enabled", "not-enabled", "wrong-node", "revoked-between", "metrics", "metrics-revoked"],
)
def test_published_http_runtime_executes_only_explicitly_enabled_node(
    jobs, tmp_path, formal_runner_binary, mode
):
    dsn, tokens, first, second, body, _ = jobs
    membership = PostgresProjectMembership(dsn)
    received = []

    class Target(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append(self.path)
            if mode in ("revoked-between", "metrics-revoked"):
                membership.replace_execution_approvals("p1", ())
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_):
            pass

    target = ThreadingHTTPServer(("127.0.0.1", 0), Target)
    thread = Thread(target=target.serve_forever, daemon=True)
    thread.start()
    gateway = None
    try:
        origin = f"http://http-job.example.test:{target.server_port}"
        editor = bearer(tokens, "editor")
        draft = first.post(
            "/api/v1/projects/p1/http-request-drafts",
            headers=editor,
            json={"request_id": "r", "source": origin + "/fixed-version"},
        ).json()
        version_url = "/api/v1/projects/p1/apis/r/versions/2"
        saved = first.put(version_url, headers=editor, json=draft).json()
        publication = first.put(
            version_url + "/publication",
            headers=editor,
            json={"content_sha256": saved["content_sha256"]},
        ).json()
        drafts = HttpDraftVersionStore(
            PostgresVersionRows(dsn, VersionTable.HTTP_DRAFT),
            PostgresVersionRows(dsn, VersionTable.HTTP_PUBLICATION),
        )
        plan = PublishedDatasetExecutionPlan(
            dataset=body["plan"]["dataset"],
            snapshot=drafts.snapshot_published("p1", "r", 2, publication["content_sha256"]),
        )
        membership.replace_execution_approvals(
            "p1",
            (ExecutionApproval(project_id="p1", **plan.authorization("p1", "SIT").model_dump()),),
        )
        body["plan"]["publication"] = publication
        response = first.put(
            "/api/v1/projects/p1/runs/runtime-job", headers=bearer(tokens), json=body
        )
        assert response.status_code == 202, response.text
        fence = response.json()["fencing_token"]
        # The production Outbox worker uses this exact operation; test drives one delivery.
        # deployment fixture owns this file; select it through the submitted actor grant.
        members_file = str(tmp_path / "members.json")
        assert os.path.exists(members_file)
        store = PostgresLeaseStore(
            dsn, execution_members=lambda: execution_member_roles(members_file)
        )
        assert store.deliver_runner_command() == "delivered"
        ca, _, pairs = certificates(tmp_path)
        gateway, port = create_server(
            store,
            "127.0.0.1:0",
            server_key=pairs["server"][0],
            server_chain=pairs["server"][1],
            runner_ca=ca,
            certificate_nodes={
                hashlib.sha256(ssl.PEM_cert_to_DER_cert(pairs["n1"][1].decode())).hexdigest(): "n"
            },
            formal_enabled=True,
            published_job_nodes=(
                {"n"}
                if mode in ("enabled", "revoked-between", "metrics", "metrics-revoked")
                else {"peer"}
                if mode == "wrong-node"
                else ()
            ),
        )
        config = tmp_path / "job-runner.json"
        config.write_text(
            json.dumps(
                {
                    "Gateway": f"127.0.0.1:{port}",
                    "ServerCA": str(tmp_path / "gateway-ca.pem"),
                    "Certificate": str(tmp_path / "n1.pem"),
                    "Key": str(tmp_path / "n1.key"),
                    "Root": str(tmp_path / "work"),
                    "Origin": origin,
                    "Endpoint": f"127.0.0.1:{target.server_port}",
                    "Result": "published_job",
                    "Python": sys.executable,
                }
            )
        )
        gateway.start()

        def stopped():
            with psycopg.connect(dsn) as db:
                return db.execute(
                    "SELECT status FROM resource_leases WHERE fencing_token = %s", (fence,)
                ).fetchone() == ("stopped",)

        with subprocess.Popen(
            [str(formal_runner_binary), "-test.run=^TestFormalPlanDeploymentRunner$"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env={
                **os.environ,
                "PTS_TEST_FORMAL_PLAN_RUNNER": str(config),
                "PTS_RUNNER_DATASET_DSN": dsn,
                **(
                    {"PTS_RUNNER_METRICS_DB": str(tmp_path / "metrics.sqlite")}
                    if mode in ("metrics", "metrics-revoked")
                    else {}
                ),
            },
        ) as runner:
            try:
                if mode in ("enabled", "revoked-between", "metrics", "metrics-revoked"):
                    eventually("published HTTP job stop evidence", stopped, timeout=10)
                    assert len(received) == (2 if mode in ("enabled", "metrics") else 1)
                    result = second.get(
                        "/api/v1/projects/p1/runs/runtime-job", headers=bearer(tokens)
                    ).json()
                    assert result["state"] == "stopped" and result["result"] == "pending"
                    if mode in ("metrics", "metrics-revoked"):
                        import sqlite3

                        from pts_platform.metrics import MetricBatch, aggregate

                        with sqlite3.connect(tmp_path / "metrics.sqlite") as db:
                            records = db.execute("SELECT payload FROM pending_batches").fetchall()
                        assert len(records) == 1
                        batch = MetricBatch.model_validate_json(records[0][0])
                        totals = aggregate((batch,), expected_producers={("http", 1)})
                        if mode == "metrics":
                            assert (
                                totals.scheduled,
                                totals.sent,
                                totals.completed,
                                totals.success,
                            ) == (2, 2, 2, 2)
                            assert not totals.incomplete
                        else:
                            assert (
                                totals.scheduled,
                                totals.sent,
                                totals.completed,
                                totals.dropped,
                            ) == (2, 1, 1, 1)
                            assert totals.incomplete
                        assert origin.encode() not in records[0][0]
                else:
                    import time

                    # Observe an established registered session while checking no commands are sent.
                    def registered():
                        with psycopg.connect(dsn) as db:
                            return db.execute(
                                "SELECT 1 FROM runner_registrations WHERE node_id = 'n'"
                            ).fetchone()

                    eventually("Runner registration", registered, timeout=5)
                    time.sleep(1.2)
                    assert received == [] and not stopped()
                output, _ = runner.communicate(input="\n", timeout=8)
                assert runner.returncode == 0, output
            finally:
                if runner.poll() is None:
                    runner.kill()
                    runner.wait(timeout=3)
    finally:
        if gateway is not None:
            gateway.stop(0).wait(timeout=3)
        target.shutdown()
        target.server_close()
        thread.join(timeout=3)


@pytest.fixture(scope="module")
def runner_cli_binary(formal_runner_binary):
    from pathlib import Path

    binary = formal_runner_binary.with_name("pts-runner")
    subprocess.run(
        [os.environ["PTS_TEST_GO"], "build", "-o", str(binary), "./cmd/pts-runner"],
        cwd=Path(__file__).resolve().parents[2] / "runner",
        check=True,
        timeout=120,
    )
    return binary


def test_production_runner_cli_registers_and_shuts_down_on_sigterm(
    jobs, tmp_path, runner_cli_binary
):
    dsn = jobs[0]
    ca, _, pairs = certificates(tmp_path)
    store = PostgresLeaseStore(dsn)
    server, port = create_server(
        store,
        "127.0.0.1:0",
        server_key=pairs["server"][0],
        server_chain=pairs["server"][1],
        runner_ca=ca,
        certificate_nodes={
            hashlib.sha256(ssl.PEM_cert_to_DER_cert(pairs["n1"][1].decode())).hexdigest(): "n"
        },
        formal_enabled=True,
        published_job_nodes={"n"},
    )
    config = tmp_path / "production-runner.json"
    config.write_text(
        json.dumps(
            {
                "node_id": "n",
                "node_name": "node",
                "gateway": f"127.0.0.1:{port}",
                "server_name": "localhost",
                "server_ca": str(tmp_path / "gateway-ca.pem"),
                "certificate": str(tmp_path / "n1.pem"),
                "key": str(tmp_path / "n1.key"),
                "root": str(tmp_path / "runtime-work"),
                "supervisor": str(runner_cli_binary.with_name("lease-supervisor")),
                "python": sys.executable,
                "published_http": True,
                "targets": {"http://example.test": ["127.0.0.1:80"]},
            }
        )
    )
    server.start()
    try:
        with subprocess.Popen(
            [str(runner_cli_binary), "--config", str(config)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        ) as runner:
            try:

                def registered():
                    with psycopg.connect(dsn) as db:
                        return db.execute(
                            "SELECT agent_version FROM runner_registrations WHERE node_id = 'n'"
                        ).fetchone() == ("0.1.0",)

                eventually("production CLI mTLS registration", registered, timeout=5)
                runner.terminate()
                output, _ = runner.communicate(timeout=8)
                assert runner.returncode == 0, output
                assert dsn not in output and "PRIVATE KEY" not in output
            finally:
                if runner.poll() is None:
                    runner.kill()
                    runner.wait(timeout=3)
    finally:
        server.stop(0).wait(timeout=3)
