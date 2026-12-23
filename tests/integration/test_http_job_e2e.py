"""Real public HTTP to supervised traffic and telemetry, with isolated CLI services."""

import hashlib
import json
import os
import signal
import socket
import sqlite3
import ssl
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import clickhouse_connect
import httpx
import psycopg
import pytest
import test_dataset_postgres as dataset_tests
import test_published_http_jobs as runner_tests
import test_runtime_access as access_tests
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from pts_platform.engines.batch import fixture_wire_digest
from pts_platform.leases.plan import PublishedDatasetExecutionPlan
from runner_deployment import eventually
from runner_tls import certificates
from test_runtime_access import bearer

formal_runner_binary = dataset_tests.formal_runner_binary
published_mock_binary = dataset_tests.published_mock_binary
runner_cli_binary = runner_tests.runner_cli_binary
deployment = access_tests.deployment
pytestmark = pytest.mark.skipif(
    not os.getenv("PTS_TEST_CLICKHOUSE_DSN"), reason="Real ClickHouse required"
)
VALUE = "synthetic-e2e-transient-value"
REF = {"secret_id": "api-key", "version": 1}
ROOT = Path(__file__).resolve().parents[2]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def service(argv, env, directory, name):
    """Own every launched process and preserve bounded, nonsecret service logs."""
    with (directory / (name + ".log")).open("w+") as log:
        process = subprocess.Popen(argv, env=env, cwd=directory, stdout=log, stderr=log)
        try:
            yield process
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGTERM if name.startswith("runner") else signal.SIGINT)
                try:
                    process.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
            log.seek(0)
            output = log.read()
            assert VALUE not in output and "PRIVATE KEY" not in output


@contextmanager
def dataset_reader(dsn):
    """Runner receives SELECT on fixed data only, without control-plane grants."""
    role = "pts_reader_" + uuid4().hex
    schema = conninfo_to_dict(dsn)["options"].split("search_path=", 1)[1]
    password = uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password)
            )
        )
        try:
            admin.execute(
                sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role)
                )
            )
            admin.execute(
                sql.SQL("GRANT SELECT ON parameter_dataset_versions TO {}").format(
                    sql.Identifier(role)
                )
            )
            reader = make_conninfo(dsn, user=role, password=password)
            with psycopg.connect(reader, autocommit=True) as db:
                assert db.execute("SELECT count(*) FROM parameter_dataset_versions").fetchone() == (
                    1,
                )
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    db.execute("SELECT * FROM resource_leases")
            yield reader
        finally:
            admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


@pytest.mark.parametrize("offline", [False, True], ids=["online", "offline-restart"])
def test_public_job_runs_through_independent_services_and_recovers_without_reexecution(
    deployment, tmp_path, runner_cli_binary, published_mock_binary, offline
):
    try:
        ips = {
            item[4][0]
            for item in socket.getaddrinfo("127.0.0.1.nip.io", 80, type=socket.SOCK_STREAM)
        }
    except OSError:
        pytest.skip("Approved loopback test DNS unavailable")
    if ips != {"127.0.0.1"}:
        pytest.skip("Approved loopback test DNS unavailable")
    dsn, members, tokens, _ = deployment
    python = os.getenv("PTS_TEST_RUNTIME_PYTHON", sys.executable)
    base_env = {key: value for key, value in os.environ.items() if not key.startswith("PTS_")}
    database = "e2e_" + uuid4().hex
    base = os.environ["PTS_TEST_CLICKHOUSE_DSN"]
    with clickhouse_connect.get_client(dsn=base, autogenerate_session_id=False) as admin:
        admin.command(f"CREATE DATABASE {database}")
        try:
            ch_dsn = urlunsplit(urlsplit(base)._replace(path="/" + database))
            with ExitStack() as stack:
                mock_log = stack.enter_context((tmp_path / "mock.log").open("w+"))
                mock = subprocess.Popen(
                    [str(published_mock_binary)],
                    stdout=subprocess.PIPE,
                    stderr=mock_log,
                    text=True,
                    cwd=tmp_path,
                )

                def stop_mock():
                    if mock.poll() is None:
                        mock.terminate()
                    mock.wait(timeout=5)
                    mock.stdout.close()

                stack.callback(stop_mock)
                mock_address = json.loads(mock.stdout.readline())["address"]
                port = urlsplit(mock_address).port
                origin = f"http://127.0.0.1.nip.io:{port}"
                api_port, gateway_port, telemetry_port = free_port(), free_port(), free_port()
                secret = tmp_path / "secrets.json"
                secret.write_text(
                    json.dumps(
                        [{"project_id": "p1", "environment": "SIT", "ref": REF, "value": VALUE}]
                    )
                )
                secret.chmod(0o600)
                placements = tmp_path / "placements.json"
                placements.write_text(
                    json.dumps(
                        [
                            {
                                "project_id": "p1",
                                "node_id": "n",
                                "max_rows": 2,
                                "ttl_seconds": 30,
                                "secret_execution": True,
                                "resources": {
                                    "cpu_millicores": 100,
                                    "memory_bytes": 67108864,
                                    "file_descriptors": 10,
                                    "connections": 1,
                                },
                            }
                        ]
                    )
                )
                env = base_env | {
                    "PTS_POSTGRES_DSN": dsn,
                    "PTS_CLICKHOUSE_DSN": ch_dsn,
                    "PTS_PROJECT_MEMBERS_FILE": str(members),
                    "PTS_SECRETS_FILE": str(secret),
                    "PTS_RUN_PLACEMENTS_FILE": str(placements),
                    "PTS_BIND_HOST": "127.0.0.1",
                    "PTS_BIND_PORT": str(api_port),
                }

                def cli(*args):
                    result = subprocess.run(
                        [python, "-I", "-m", "pts_platform.cli", *args],
                        env=env,
                        cwd=tmp_path,
                        capture_output=True,
                        text=True,
                        timeout=20,
                    )
                    (tmp_path / (args[0] + ".log")).write_text(result.stdout + result.stderr)
                    assert result.returncode == 0, result.stdout + result.stderr

                cli("migrate")
                with psycopg.connect(dsn) as db:
                    db.execute(
                        "INSERT INTO resource_host_budgets VALUES "
                        "('h',1000,536870912,100,100,100,5)"
                    )
                    db.execute(
                        "INSERT INTO runner_nodes VALUES ('n','h',1000,536870912,100,100,100,5)"
                    )
                api_process = stack.enter_context(
                    service([python, "-I", "-m", "pts_platform.cli", "serve"], env, tmp_path, "api")
                )
                api = stack.enter_context(
                    httpx.Client(
                        base_url=f"http://127.0.0.1:{api_port}", timeout=5, trust_env=False
                    )
                )

                def ready():
                    assert api_process.poll() is None, (tmp_path / "api.log").read_text()
                    try:
                        return api.get("/health/ready").status_code == 200
                    except httpx.ConnectError:
                        return False

                eventually("standalone API ready", ready, timeout=10)
                assert api.get("/api/v1/projects").status_code == 401

                def call(method, path, *, actor="editor", **kwargs):
                    response = api.request(
                        method,
                        path,
                        headers=bearer(tokens, actor) | kwargs.pop("headers", {}),
                        **kwargs,
                    )
                    assert 200 <= response.status_code < 300, response.text
                    return response.json()

                dataset = call(
                    "PUT",
                    "/api/v1/projects/p1/datasets/data/versions/1",
                    headers={
                        "Content-Type": "text/csv",
                        "x-dataset-columns": json.dumps([{"name": "account"}]),
                    },
                    content=b"account\na\nb\n",
                )
                draft = call(
                    "POST",
                    "/api/v1/projects/p1/http-request-drafts",
                    json={
                        "request_id": "r",
                        "source": origin + "/v1/verify?namespace=e2e",
                    },
                )
                # Authorization is one of the Mock's digested wire fields.
                draft["config"]["headers"] = [
                    {"name": "Authorization", "value": REF, "sensitive": True}
                ]
                asset = "/api/v1/projects/p1/apis/r/versions/1"
                saved = call("PUT", asset, json=draft)
                publication = call(
                    "PUT",
                    asset + "/publication",
                    json={
                        "content_sha256": saved["content_sha256"],
                    },
                )
                snapshot = call(
                    "GET",
                    asset + "/publication/snapshot",
                    params={
                        "content_sha256": publication["content_sha256"],
                    },
                )
                plan = PublishedDatasetExecutionPlan(
                    dataset={"dataset_ref": dataset["ref"]}, snapshot=snapshot
                )
                approvals = tmp_path / "approvals.json"
                approvals.write_text(
                    json.dumps(
                        [
                            {
                                "project_id": "p1",
                                **plan.authorization("p1", "SIT").model_dump(mode="json"),
                            }
                        ]
                    )
                )
                cli("approvals", "p1", str(approvals))
                certificates(tmp_path)
                catalog = tmp_path / "certificate-nodes.json"
                catalog.write_text(
                    json.dumps(
                        {
                            hashlib.sha256(
                                ssl.PEM_cert_to_DER_cert((tmp_path / "n1.pem").read_text())
                            ).hexdigest(): "n"
                        }
                    )
                )
                nodes = tmp_path / "nodes.json"
                nodes.write_text('["n"]')
                tls_args = [
                    "--server-key",
                    str(tmp_path / "server.key"),
                    "--server-chain",
                    str(tmp_path / "server.pem"),
                    "--runner-ca",
                    str(tmp_path / "runner-ca.pem"),
                    "--certificate-nodes",
                    str(catalog),
                ]

                def start_python(name, module, *args):
                    return stack.enter_context(
                        service(
                            [python, "-I", "-m", "pts_platform." + module, *args],
                            env,
                            tmp_path,
                            name,
                        )
                    )

                start_python(
                    "gateway",
                    "runner_gateway",
                    "--listen",
                    f"127.0.0.1:{gateway_port}",
                    *tls_args,
                    "--enable-formal-plans",
                    "--published-http-nodes",
                    str(nodes),
                    "--runtime-secret-nodes",
                    str(nodes),
                )
                start_python("outbox", "runner_command_worker")

                def start_telemetry():
                    start_python(
                        "telemetry",
                        "telemetry_gateway",
                        "--listen",
                        f"127.0.0.1:{telemetry_port}",
                        *tls_args,
                    )

                if not offline:
                    start_telemetry()
                reader_dsn = stack.enter_context(dataset_reader(dsn))
                root = tmp_path / "work"
                config = tmp_path / "runner.json"
                config.write_text(
                    json.dumps(
                        {
                            "node_id": "n",
                            "node_name": "node",
                            "gateway": f"127.0.0.1:{gateway_port}",
                            "server_name": "localhost",
                            "server_ca": str(tmp_path / "gateway-ca.pem"),
                            "certificate": str(tmp_path / "n1.pem"),
                            "key": str(tmp_path / "n1.key"),
                            "root": str(root),
                            "supervisor": str(runner_cli_binary.with_name("lease-supervisor")),
                            "python": python,
                            "published_http": True,
                            "runtime_secrets": True,
                            "targets": {origin: [f"127.0.0.1:{port}"]},
                            "telemetry_endpoint": f"127.0.0.1:{telemetry_port}",
                            "telemetry_server_name": "localhost",
                        }
                    )
                )

                def start_runner(name):
                    return stack.enter_context(
                        service(
                            [str(runner_cli_binary), "--config", str(config)],
                            base_env | {"PTS_RUNNER_DATASET_DSN": reader_dsn},
                            tmp_path,
                            name,
                        )
                    )

                runner = start_runner("runner-first")

                def registered():
                    with psycopg.connect(dsn) as db:
                        return db.execute(
                            "SELECT 1 FROM runner_registrations WHERE node_id='n'"
                        ).fetchone()

                eventually("standalone Runner registered", registered, timeout=10)
                mock_api = stack.enter_context(
                    httpx.Client(base_url=mock_address, timeout=3, trust_env=False)
                )
                digest = fixture_wire_digest(
                    {
                        "method": "GET",
                        "url": origin + "/v1/verify?namespace=e2e",
                        "headers": {"Authorization": VALUE},
                        "body": None,
                    }
                )
                mock_api.post(
                    "/__admin/expect?namespace=e2e",
                    json={
                        "digests": [digest, digest],
                    },
                ).raise_for_status()
                run = "/api/v1/projects/p1/runs/e2e"
                accepted = call(
                    "PUT",
                    run,
                    actor="operator",
                    json={
                        "environment": "SIT",
                        "plan": {
                            "publication": publication,
                            "dataset": {"dataset_ref": dataset["ref"]},
                        },
                        "rows": 2,
                    },
                )

                def stopped():
                    with psycopg.connect(dsn) as db:
                        return db.execute(
                            "SELECT status,dataset_exhaustion FROM resource_leases "
                            "WHERE fencing_token=%s",
                            (accepted["fencing_token"],),
                        ).fetchone() == ("stopped", "stop_run")

                eventually("real worker exhausted and stopped", stopped, timeout=15)

                def pending():
                    with sqlite3.connect(root / "metrics.sqlite") as db:
                        return db.execute("SELECT count(*) FROM pending_batches").fetchone()[0]

                if offline:
                    assert pending() == 1
                    before = call("GET", run + "/result", actor="operator")
                    assert before["result"] == "INCONCLUSIVE"
                    runner.terminate()
                    assert runner.wait(timeout=12) == 0
                    assert pending() == 1
                    start_telemetry()
                    start_runner("runner-restarted")
                eventually(
                    "actual CH ACK cleared durable queue", lambda: pending() == 0, timeout=15
                )
                result = call("GET", run + "/result", actor="operator")
                assert result["result"] == "PASS", result
                assert result["reason"] == "EXECUTION_COMPLETE"
                assert result["metrics"]["sent"] == result["metrics"]["success"] == 2
                verification = mock_api.get("/__admin/verification?namespace=e2e").json()
                assert verification == {"received": 2, "matched": 2, "mismatched": 0}
                with psycopg.connect(dsn) as db:
                    persisted = db.execute(
                        "SELECT plan::text FROM dataset_execution_plans"
                    ).fetchall()
                    audit = db.execute(
                        "SELECT row_to_json(a)::text FROM project_execution_audit a"
                    ).fetchall()
                assert VALUE not in json.dumps(persisted + audit)
                with clickhouse_connect.get_client(dsn=ch_dsn, autogenerate_session_id=False) as ch:
                    payloads = ch.query("SELECT payload FROM perf_metric_batches").result_rows
                    assert len(payloads) == 1 and VALUE not in str(payloads)
                with sqlite3.connect(root / "metrics.sqlite") as db:
                    assert VALUE.encode() not in db.serialize()
                evidence_dir = os.getenv("PTS_TEST_E2E_EVIDENCE")
                if evidence_dir:
                    destination = Path(evidence_dir) / ("offline-restart" if offline else "online")
                    destination.mkdir(parents=True, exist_ok=True)
                    (destination / "result.json").write_text(
                        json.dumps(
                            {
                                "result": result,
                                "mock": verification,
                                "offline_restart": offline,
                                "runner_control_table_read_denied": True,
                            },
                            indent=2,
                        )
                    )
            # ExitStack stops every service before role/schema/database teardown.
            if evidence_dir:
                for log in tmp_path.glob("*.log"):
                    assert VALUE not in log.read_text()
                    (destination / log.name).write_text(log.read_text())
        finally:
            admin.command(f"DROP DATABASE IF EXISTS {database} SYNC")
