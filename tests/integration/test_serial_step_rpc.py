"""Exact persisted serial position is rechecked over real mTLS and PostgreSQL."""

import hashlib
import ssl

import grpc
import psycopg
import pytest
import test_http_jobs as job_tests
import test_runtime_access as access_tests
from pts_platform.execution_authorization import ExecutionApproval
from pts_platform.http_spec.assets import HttpDraftVersionStore
from pts_platform.http_spec.models import checksum
from pts_platform.http_spec.scenarios import (
    HttpScenarioDraftVersionStore,
    SerialHttpScenarioDraft,
    serial_execution_authorization,
)
from pts_platform.identities import manage_identity
from pts_platform.leases import PostgresLeaseStore
from pts_platform.project_membership import PostgresProjectMembership, execution_member_roles
from pts_platform.runner_gateway import create_server
from pts_platform.runner_proto import runner_pb2 as wire
from pts_platform.runner_proto.runner_pb2_grpc import RunnerGatewayStub
from pts_platform.version_storage import PostgresVersionRows, VersionTable
from runner_tls import certificates
from test_runtime_access import bearer

jobs = job_tests.jobs
deployment = access_tests.deployment


@pytest.fixture
def staged_step(jobs, tmp_path):
    dsn, tokens, api, _, body, single_approval = jobs
    drafts = HttpDraftVersionStore(
        PostgresVersionRows(dsn, VersionTable.HTTP_DRAFT),
        PostgresVersionRows(dsn, VersionTable.HTTP_PUBLICATION),
    )
    scenarios = HttpScenarioDraftVersionStore(
        PostgresVersionRows(dsn, VersionTable.HTTP_SCENARIO_DRAFT), drafts
    )
    publication = body["plan"]["publication"]
    draft = SerialHttpScenarioDraft.model_validate(
        {
            "mode": "serial",
            "steps": [publication, publication],
        }
    )
    saved = scenarios.save("p1", "serial", 1, draft)
    snapshot = scenarios.snapshot("p1", "serial", 1, saved.content_sha256)
    serial_approval = ExecutionApproval(
        project_id="p1", **serial_execution_authorization(snapshot, "SIT").model_dump()
    )
    membership = PostgresProjectMembership(dsn)
    membership.replace_execution_approvals("p1", (single_approval, serial_approval))
    response = api.put("/api/v1/projects/p1/runs/serial-step", headers=bearer(tokens), json=body)
    assert response.status_code == 202, response.text
    members = tmp_path / "members.json"
    store = PostgresLeaseStore(dsn, execution_members=lambda: execution_member_roles(str(members)))
    assert store.deliver_runner_command() == "delivered"
    with psycopg.connect(dsn) as db:
        db.execute("INSERT INTO runner_nodes VALUES ('peer','h',1000,536870912,100,100,100,5)")
        command = db.execute("SELECT event_id FROM runner_commands WHERE formal").fetchone()[0]
    # Register via the actual RPC below before staging the trusted selection.
    return {
        "dsn": dsn,
        "members": members,
        "store": store,
        "membership": membership,
        "command": command,
        "fence": response.json()["fencing_token"],
        "single": single_approval,
        "serial": serial_approval,
        "snapshot": snapshot,
        "content_sha256": saved.content_sha256,
    }


@pytest.mark.parametrize(
    "mode",
    [
        "authorized",
        "revoked-after-first",
        "same-digest-other-position",
        "wrong-plan",
        "wrong-step-digest",
        "wrong-command",
        "wrong-fence",
        "peer",
        "missing-identity",
        "identity-corrupted",
        "single-approval-revoked",
        "serial-approval-revoked",
        "role-revoked",
        "identity-disabled",
        "expired",
        "disabled",
        "not-enabled-node",
        "formal-disabled",
        "missing-step",
        "zero-position",
        "large-position",
        "malformed-digest",
    ],
)
def test_serial_rpc_requires_exact_current_persisted_identity(staged_step, tmp_path, mode):
    item = staged_step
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
        formal_enabled=mode != "formal-disabled",
        published_job_nodes={"n", "peer"},
        serial_step_nodes=()
        if mode in ("disabled", "formal-disabled")
        else {"peer"}
        if mode == "not-enabled-node"
        else {"n", "peer"},
    )
    server.start()
    try:
        cert = "n2" if mode == "peer" else "n1"
        credentials = grpc.ssl_channel_credentials(gateway_ca, pairs[cert][0], pairs[cert][1])
        # Staging is trusted server-side setup, never an RPC operation available to Runner.
        owner_credentials = grpc.ssl_channel_credentials(gateway_ca, pairs["n1"][0], pairs["n1"][1])
        with grpc.secure_channel(
            f"127.0.0.1:{port}",
            owner_credentials,
            options=(("grpc.ssl_target_name_override", "localhost"),),
        ) as owner_channel:
            RunnerGatewayStub(owner_channel).Register(
                wire.RegisterRequest(node_id="n", node_name="n", agent_version="test"), timeout=3
            )
        identity = item["store"].stage_serial_step_identity(
            "n",
            item["command"],
            item["fence"],
            scenario_id="serial",
            version=1,
            content_sha256=item["content_sha256"],
            snapshot_digest=item["snapshot"].digest,
            step_number=2,
        )
        assert (
            checksum(item["snapshot"].payload.steps[0].model_dump(mode="json"))
            == identity.step_sha256
        )
        request = wire.AuthorizeSerialConnectionRequest(
            command_id=item["command"],
            fencing_token=item["fence"],
            step=wire.SerialStepIdentity(
                plan_sha256=identity.plan_sha256,
                step_number=2,
                step_sha256=identity.step_sha256,
            ),
        )
        if mode == "same-digest-other-position":
            request.step.step_number = 1
        elif mode == "wrong-plan":
            request.step.plan_sha256 = item["single"].plan_sha256
        elif mode == "wrong-step-digest":
            request.step.step_sha256 = "0" * 64
        elif mode == "wrong-command":
            request.command_id += 1
        elif mode == "wrong-fence":
            request.fencing_token += 1
        elif mode == "single-approval-revoked":
            item["membership"].replace_execution_approvals("p1", (item["serial"],))
        elif mode == "serial-approval-revoked":
            item["membership"].replace_execution_approvals("p1", (item["single"],))
        elif mode == "role-revoked":
            item["membership"].change("p1", "admin", "operator", "operator", None)
        elif mode == "identity-disabled":
            manage_identity(item["members"], "disable", "operator")
        elif mode == "missing-step":
            request.ClearField("step")
        elif mode == "zero-position":
            request.step.step_number = 0
        elif mode == "large-position":
            request.step.step_number = 101
        elif mode == "malformed-digest":
            request.step.step_sha256 = "A" * 64
        elif mode in ("missing-identity", "identity-corrupted", "expired"):
            with psycopg.connect(item["dsn"]) as db:
                if mode == "missing-identity":
                    db.execute("DELETE FROM serial_step_identities")
                elif mode == "identity-corrupted":
                    db.execute("UPDATE serial_step_identities SET identity = '{}'::jsonb")
                else:
                    db.execute("UPDATE resource_leases SET expires_at=now()-interval '1 second'")
        with grpc.secure_channel(
            f"127.0.0.1:{port}",
            credentials,
            options=(("grpc.ssl_target_name_override", "localhost"),),
        ) as channel:
            stub = RunnerGatewayStub(channel)
            if mode == "peer":
                stub.Register(
                    wire.RegisterRequest(node_id="peer", node_name="peer", agent_version="test"),
                    timeout=3,
                )
            if mode == "revoked-after-first":
                stub.AuthorizeSerialConnection(request, timeout=3)
                item["membership"].replace_execution_approvals("p1", (item["single"],))
            if mode == "authorized":
                stub.AuthorizeSerialConnection(request, timeout=3)
                stub.AuthorizeSerialConnection(request, timeout=3)
            else:
                with pytest.raises(grpc.RpcError) as error:
                    stub.AuthorizeSerialConnection(request, timeout=3)
                assert error.value.code() in (
                    grpc.StatusCode.PERMISSION_DENIED,
                    grpc.StatusCode.FAILED_PRECONDITION,
                    grpc.StatusCode.NOT_FOUND,
                    grpc.StatusCode.INVALID_ARGUMENT,
                )
    finally:
        server.stop(0).wait(timeout=3)
    with psycopg.connect(item["dsn"]) as db:
        # Identity RPC cannot itself create leases, steps, completions or metric records.
        assert db.execute("SELECT count(*) FROM resource_leases").fetchone() == (1,)
        assert db.execute("SELECT status FROM resource_leases").fetchone() == ("active",)


@pytest.mark.parametrize("formal,published", [(False, {"n"}), (True, {"peer"})])
def test_serial_node_configuration_cannot_extend_formal_published_allowlist(
    tmp_path, formal, published
):
    ca, _, pairs = certificates(tmp_path)
    with pytest.raises(ValueError, match="invalid serial step node configuration"):
        create_server(
            None,
            "127.0.0.1:0",
            server_key=pairs["server"][0],
            server_chain=pairs["server"][1],
            runner_ca=ca,
            certificate_nodes={},
            formal_enabled=formal,
            published_job_nodes=published,
            serial_step_nodes={"n"},
        )
