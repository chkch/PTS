"""Runtime values are available only through the bound node/command/fence/plan RPC."""

import hashlib
import json
import os
import ssl

import grpc
import psycopg
import pytest
import test_http_jobs as job_tests
import test_published_http_jobs as runner_tests
import test_runtime_access as access_tests
from pts_platform.control_plane import app_from_environment
from pts_platform.execution_authorization import ExecutionApproval
from pts_platform.http_spec.assets import HttpDraftVersionStore
from pts_platform.identities import manage_identity
from pts_platform.leases import PostgresLeaseStore
from pts_platform.leases.plan import PublishedDatasetExecutionPlan
from pts_platform.project_membership import PostgresProjectMembership, execution_member_roles
from pts_platform.runner_gateway import create_server
from pts_platform.runner_proto import runner_pb2 as wire
from pts_platform.runner_proto.runner_pb2_grpc import RunnerGatewayStub
from pts_platform.secrets import ProjectSecretProvider
from pts_platform.version_storage import PostgresVersionRows, VersionTable
from runner_tls import certificates
from test_runtime_access import bearer

jobs = job_tests.jobs
deployment = access_tests.deployment
VALUE = "synthetic-runtime-value-never-persisted"
REF = {"secret_id": "api-key", "version": 1}


@pytest.fixture
def secret_job(jobs, tmp_path):
    dsn, tokens, plain, _, body, _ = jobs
    members = tmp_path / "members.json"
    path = tmp_path / "secrets.json"
    path.write_text(
        json.dumps([{"project_id": "p1", "environment": "SIT", "ref": REF, "value": VALUE}])
    )
    path.chmod(0o600)
    placement = tmp_path / "placements.json"
    entries = json.loads(placement.read_text())
    entries[0]["secret_execution"] = True
    placement.write_text(json.dumps(entries))
    provider = ProjectSecretProvider(path, members, PostgresProjectMembership(dsn))
    env = {
        "PTS_PROJECT_MEMBERS_FILE": str(members),
        "PTS_DATASET_POSTGRES_DSN": dsn,
        "PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN": dsn,
        "PTS_DURABLE_EXECUTION_APPROVALS": "1",
        "PTS_RUN_PLACEMENTS_FILE": str(placement),
    }
    app = app_from_environment(env)
    app.state.run_service.configure_secrets(provider)
    from fastapi.testclient import TestClient

    api = TestClient(app)
    draft = plain.post(
        "/api/v1/projects/p1/http-request-drafts",
        headers=bearer(tokens, "editor"),
        json={"request_id": "r", "source": "https://example.test/secret"},
    ).json()
    draft["config"]["headers"] = [{"name": "x-api-key", "value": REF, "sensitive": True}]
    key = "/api/v1/projects/p1/apis/r/versions/2"
    saved = api.put(key, headers=bearer(tokens, "editor"), json=draft)
    assert saved.status_code == 200, saved.text
    publication = api.put(
        key + "/publication",
        headers=bearer(tokens, "editor"),
        json={"content_sha256": saved.json()["content_sha256"]},
    ).json()
    drafts = HttpDraftVersionStore(
        PostgresVersionRows(dsn, VersionTable.HTTP_DRAFT),
        PostgresVersionRows(dsn, VersionTable.HTTP_PUBLICATION),
    )
    plan = PublishedDatasetExecutionPlan(
        dataset=body["plan"]["dataset"],
        snapshot=drafts.snapshot_published("p1", "r", 2, publication["content_sha256"]),
    )
    membership = PostgresProjectMembership(dsn)
    approval = ExecutionApproval(project_id="p1", **plan.authorization("p1", "SIT").model_dump())
    membership.replace_execution_approvals("p1", (approval,))
    body["plan"]["publication"] = publication
    response = api.put("/api/v1/projects/p1/runs/secret-job", headers=bearer(tokens), json=body)
    assert response.status_code == 202, response.text
    store = PostgresLeaseStore(dsn, execution_members=lambda: execution_member_roles(str(members)))
    assert store.deliver_runner_command() == "delivered"
    with psycopg.connect(dsn) as db:
        db.execute("INSERT INTO runner_nodes VALUES ('peer','h',1000,536870912,100,100,100,5)")
        event = db.execute("SELECT event_id FROM runner_commands WHERE formal").fetchone()[0]
    return {
        "dsn": dsn,
        "path": path,
        "members": members,
        "tokens": tokens,
        "api": api,
        "body": body,
        "provider": provider,
        "store": store,
        "membership": membership,
        "plan": plan,
        "fence": response.json()["fencing_token"],
        "event": event,
        "approval": approval,
    }


@pytest.mark.parametrize(
    "scenario",
    [
        "authorized",
        "peer",
        "wrong-fence",
        "wrong-command",
        "wrong-digest",
        "wrong-ref",
        "wrong-version",
        "duplicates",
        "no-refs",
        "role-revoked",
        "identity-disabled",
        "approval-revoked",
        "secret-removed",
        "wrong-environment",
        "secret-file-missing",
        "expired",
        "disabled",
    ],
)
def test_secret_rpc_is_bound_to_current_node_plan_identity_and_fixed_reference(
    secret_job, tmp_path, scenario
):
    item = secret_job
    ca, gateway_ca, pairs = certificates(tmp_path)
    mapping = {
        hashlib.sha256(ssl.PEM_cert_to_DER_cert(pairs[cert][1].decode())).hexdigest(): node
        for cert, node in (("n1", "n"), ("n2", "peer"))
    }
    server, port = create_server(
        item["store"],
        "127.0.0.1:0",
        server_key=pairs["server"][0],
        server_chain=pairs["server"][1],
        runner_ca=ca,
        certificate_nodes=mapping,
        formal_enabled=True,
        published_job_nodes={"n", "peer"},
        runtime_secret_nodes=() if scenario == "disabled" else {"n", "peer"},
        secret_provider=item["provider"],
    )
    server.start()
    cert = "n2" if scenario == "peer" else "n1"
    credentials = grpc.ssl_channel_credentials(gateway_ca, pairs[cert][0], pairs[cert][1])
    try:
        with grpc.secure_channel(
            f"127.0.0.1:{port}",
            credentials,
            options=(("grpc.ssl_target_name_override", "localhost"),),
        ) as channel:
            stub = RunnerGatewayStub(channel)
            node = "peer" if scenario == "peer" else "n"
            stub.Register(
                wire.RegisterRequest(node_id=node, node_name=node, agent_version="test"), timeout=3
            )
            request = wire.ResolveRuntimeSecretsRequest(
                command_id=item["event"],
                fencing_token=item["fence"],
                plan_sha256=item["approval"].plan_sha256,
                references=[wire.RuntimeSecretReference(**REF)],
            )
            if scenario == "wrong-fence":
                request.fencing_token += 1
            elif scenario == "wrong-command":
                request.command_id += 1
            elif scenario == "wrong-digest":
                request.plan_sha256 = "0" * 64
            elif scenario == "wrong-ref":
                request.references[0].secret_id = "other"
            elif scenario == "wrong-version":
                request.references[0].version = 2
            elif scenario == "duplicates":
                request.references.append(request.references[0])
            elif scenario == "no-refs":
                del request.references[:]
            elif scenario == "role-revoked":
                item["membership"].change("p1", "admin", "operator", "operator", None)
            elif scenario == "identity-disabled":
                manage_identity(item["members"], "disable", "operator")
            elif scenario == "approval-revoked":
                item["membership"].replace_execution_approvals("p1", ())
            elif scenario == "secret-removed":
                item["path"].write_text("[]")
            elif scenario == "wrong-environment":
                item["path"].write_text(
                    json.dumps(
                        [{"project_id": "p1", "environment": "PRE", "ref": REF, "value": VALUE}]
                    )
                )
            elif scenario == "secret-file-missing":
                item["path"].unlink()
            elif scenario == "expired":
                with psycopg.connect(item["dsn"]) as db:
                    db.execute("UPDATE resource_leases SET expires_at=now()-interval '1 second'")
            if scenario == "authorized":
                response = stub.ResolveRuntimeSecrets(request, timeout=3)
                assert len(response.secrets) == 1 and response.secrets[0].value == VALUE
            else:
                with pytest.raises(grpc.RpcError) as error:
                    stub.ResolveRuntimeSecrets(request, timeout=3)
                assert error.value.code() in (
                    grpc.StatusCode.PERMISSION_DENIED,
                    grpc.StatusCode.NOT_FOUND,
                    grpc.StatusCode.INVALID_ARGUMENT,
                    grpc.StatusCode.FAILED_PRECONDITION,
                )
                assert VALUE not in error.value.details()
    finally:
        server.stop(0).wait(timeout=3)
    with psycopg.connect(item["dsn"]) as db:
        plans = db.execute("SELECT plan::text FROM dataset_execution_plans").fetchall()
        audit = db.execute("SELECT row_to_json(a)::text FROM project_execution_audit a").fetchall()
    assert VALUE not in json.dumps(plans + audit)


def test_secret_api_defaults_and_missing_values_do_not_reserve_more_resources(secret_job, jobs):
    item = secret_job
    headers = bearer(item["tokens"])
    denied = jobs[2].put(
        "/api/v1/projects/p1/runs/unconfigured", headers=headers, json=item["body"]
    )
    assert denied.status_code == 422
    item["path"].write_text("[]")
    denied = item["api"].put(
        "/api/v1/projects/p1/runs/missing-secret", headers=headers, json=item["body"]
    )
    assert denied.status_code == 403 and denied.json() == {
        "detail": {"code": "SECRET_ACCESS_DENIED"}
    }
    with psycopg.connect(item["dsn"]) as db:
        assert db.execute("SELECT count(*) FROM resource_leases").fetchone() == (1,)


formal_runner_binary = runner_tests.formal_runner_binary
runner_cli_binary = runner_tests.runner_cli_binary


@pytest.mark.parametrize("mode", ["enabled", "removed-between", "not-enabled"])
def test_production_cli_resolves_secrets_per_request_without_persisting_values(
    secret_job, tmp_path, runner_cli_binary, mode
):
    import socket
    import sqlite3
    import subprocess
    import sys
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    from pts_platform.metrics import MetricBatch, aggregate
    from runner_deployment import eventually

    try:
        addresses = {
            entry[4][0]
            for entry in socket.getaddrinfo("127.0.0.1.nip.io", 80, type=socket.SOCK_STREAM)
        }
    except OSError:
        pytest.skip("Approved loopback test DNS unavailable")
    if addresses != {"127.0.0.1"}:
        pytest.skip("Approved loopback test DNS unavailable")
    item = secret_job
    with psycopg.connect(item["dsn"]) as db:
        # The fixture's first lease has never started; keep it out of this new test stream.
        db.execute("UPDATE resource_leases SET status='stopped',closed_at=clock_timestamp()")
    seen = []

    class Target(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("X-API-Key") == VALUE)
            if mode == "removed-between":
                item["path"].write_text("[]")
            self.send_response(204 if seen[-1] else 401)
            self.end_headers()

        def log_message(self, *_):
            pass

    target = ThreadingHTTPServer(("127.0.0.1", 0), Target)
    thread = Thread(target=target.serve_forever, daemon=True)
    thread.start()
    server = None
    try:
        origin = f"http://127.0.0.1.nip.io:{target.server_port}"
        draft = (
            item["api"]
            .post(
                "/api/v1/projects/p1/http-request-drafts",
                headers=bearer(item["tokens"], "editor"),
                json={"request_id": "r", "source": origin + "/approved"},
            )
            .json()
        )
        draft["config"]["headers"] = [{"name": "x-api-key", "value": REF, "sensitive": True}]
        key = "/api/v1/projects/p1/apis/r/versions/3"
        saved = item["api"].put(key, headers=bearer(item["tokens"], "editor"), json=draft).json()
        publication = (
            item["api"]
            .put(
                key + "/publication",
                headers=bearer(item["tokens"], "editor"),
                json={"content_sha256": saved["content_sha256"]},
            )
            .json()
        )
        drafts = HttpDraftVersionStore(
            PostgresVersionRows(item["dsn"], VersionTable.HTTP_DRAFT),
            PostgresVersionRows(item["dsn"], VersionTable.HTTP_PUBLICATION),
        )
        plan = PublishedDatasetExecutionPlan(
            dataset=item["body"]["plan"]["dataset"],
            snapshot=drafts.snapshot_published("p1", "r", 3, publication["content_sha256"]),
        )
        item["membership"].replace_execution_approvals(
            "p1",
            (ExecutionApproval(project_id="p1", **plan.authorization("p1", "SIT").model_dump()),),
        )
        body = dict(item["body"])
        body["plan"] = {**body["plan"], "publication": publication}
        response = item["api"].put(
            "/api/v1/projects/p1/runs/cli-secret", headers=bearer(item["tokens"]), json=body
        )
        assert response.status_code == 202, response.text
        fence = response.json()["fencing_token"]
        assert item["store"].deliver_runner_command() == "delivered"
        ca, _, pairs = certificates(tmp_path)
        mapping = {
            hashlib.sha256(ssl.PEM_cert_to_DER_cert(pairs["n1"][1].decode())).hexdigest(): "n"
        }
        server, port = create_server(
            item["store"],
            "127.0.0.1:0",
            server_key=pairs["server"][0],
            server_chain=pairs["server"][1],
            runner_ca=ca,
            certificate_nodes=mapping,
            formal_enabled=True,
            published_job_nodes={"n"},
            runtime_secret_nodes={"n"},
            secret_provider=item["provider"],
        )
        config = tmp_path / "runner.json"
        root = tmp_path / "secret-work"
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
                    "root": str(root),
                    "supervisor": str(runner_cli_binary.with_name("lease-supervisor")),
                    "python": sys.executable,
                    "published_http": True,
                    "runtime_secrets": mode != "not-enabled",
                    "targets": {origin: [f"127.0.0.1:{target.server_port}"]},
                }
            )
        )

        def registered():
            with psycopg.connect(item["dsn"]) as db:
                return db.execute("SELECT 1 FROM runner_registrations WHERE node_id='n'").fetchone()

        def stopped():
            with psycopg.connect(item["dsn"]) as db:
                return db.execute(
                    "SELECT status FROM resource_leases WHERE fencing_token=%s", (fence,)
                ).fetchone() == ("stopped",)

        server.start()
        with subprocess.Popen(
            [str(runner_cli_binary), "--config", str(config)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env={**os.environ, "PTS_RUNNER_DATASET_DSN": item["dsn"]},
        ) as runner:
            try:
                eventually("production secret Runner registered", registered, timeout=5)
                if mode == "not-enabled":
                    time.sleep(1.2)
                    assert seen == [] and not stopped()
                else:
                    eventually("production secret job completed/stopped", stopped, timeout=12)
                    assert seen == ([True, True] if mode == "enabled" else [True])
                    with sqlite3.connect(root / "metrics.sqlite") as db:
                        rows = db.execute("SELECT payload FROM pending_batches").fetchall()
                    assert len(rows) == 1 and VALUE.encode() not in rows[0][0]
                    batch = MetricBatch.model_validate_json(rows[0][0])
                    total = aggregate((batch,))
                    assert total.sent == total.completed == (2 if mode == "enabled" else 1)
                    assert total.incomplete is (mode != "enabled")
                runner.terminate()
                output, _ = runner.communicate(timeout=10)
                assert runner.returncode == 0, output
                assert VALUE not in output
            finally:
                if runner.poll() is None:
                    runner.kill()
                    runner.wait(timeout=3)
        with psycopg.connect(item["dsn"]) as db:
            persisted = db.execute("SELECT plan::text FROM dataset_execution_plans").fetchall()
        assert VALUE not in json.dumps(persisted)
    finally:
        if server is not None:
            server.stop(0).wait(timeout=3)
        target.shutdown()
        target.server_close()
        thread.join(timeout=3)
