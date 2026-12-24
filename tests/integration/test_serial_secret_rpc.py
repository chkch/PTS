"""Real PG and mTLS bind full serial secrets to the exact currently approved step."""

import hashlib
import json
import ssl

import grpc
import psycopg
import pytest
import test_serial_plan_reservation as reservation_tests
from pts_platform.execution_authorization import ExecutionApproval
from pts_platform.http_spec.draft import HttpRequestDraft
from pts_platform.http_spec.models import checksum
from pts_platform.http_spec.scenarios import SerialHttpScenarioDraft
from pts_platform.identities import manage_identity
from pts_platform.leases.models import LeaseError
from pts_platform.leases.plan import (
    SerialDatasetExecutionAdmissionRequest,
    SerialDatasetExecutionPlan,
    SerialDatasetExecutionSelection,
)
from pts_platform.project_membership import PostgresProjectMembership
from pts_platform.runner_gateway import create_server
from pts_platform.runner_proto import runner_pb2 as wire
from pts_platform.runner_proto.runner_pb2_grpc import RunnerGatewayStub
from pts_platform.secrets import ProjectSecretProvider
from runner_tls import certificates

jobs = reservation_tests.jobs
deployment = reservation_tests.deployment
serial_reservation = reservation_tests.serial_reservation
REFS = [{"secret_id": name, "version": 1} for name in ("first-a", "first-b", "next-step")]
VALUES = ["private.serial.value." + str(i) for i in range(3)]


def secret_plan(item, refs):
    publications = []
    for i, group in enumerate(refs):
        draft = HttpRequestDraft.model_validate(
            {
                "spec": {"project_id": "p1", "request_id": f"secret-{i}", "path": f"/step-{i}"},
                "config": {
                    "base_url": "https://example.test",
                    "headers": [
                        {"name": f"x-key-{n}", "value": ref} for n, ref in enumerate(group)
                    ],
                },
            }
        )
        saved = item["drafts"].save("p1", f"secret-{i}", 1, draft)
        publications.append(item["drafts"].publish("p1", f"secret-{i}", 1, saved.content_sha256))
    saved = item["scenarios"].save(
        "p1",
        "secret-chain",
        1,
        SerialHttpScenarioDraft(
            mode="serial", steps=[item.model_dump(mode="json") for item in publications]
        ),
    )
    snapshot = item["scenarios"].snapshot("p1", "secret-chain", 1, saved.content_sha256)
    plan = SerialDatasetExecutionPlan(snapshot=snapshot, dataset=item["plan"].dataset)
    approval = ExecutionApproval(project_id="p1", **plan.authorization("p1", "SIT").model_dump())
    item["membership"].replace_execution_approvals("p1", (approval,))
    selection = SerialDatasetExecutionAdmissionRequest(
        environment="SIT",
        plan=SerialDatasetExecutionSelection(scenario=plan.reference(), dataset=plan.dataset),
    )
    return plan, approval, selection


@pytest.fixture
def serial_secret(serial_reservation, tmp_path):
    item = serial_reservation
    plan, approval, selection = secret_plan(item, (REFS[:2], REFS[2:]))
    grant = item["reserve"](selection)
    assert item["ledger"].deliver_runner_command() == "delivered"
    (command,) = item["ledger"].list_staged_serial_commands("n")
    path = tmp_path / "serial-secrets.json"
    path.write_text(
        json.dumps(
            [
                {"project_id": "p1", "environment": "SIT", "ref": ref, "value": value}
                for ref, value in zip(REFS, VALUES, strict=True)
            ]
        )
    )
    path.chmod(0o600)
    provider = ProjectSecretProvider(
        path, tmp_path / "members.json", PostgresProjectMembership(item["dsn"])
    )

    def step(row=0, number=1, revision=0):
        return wire.SerialStepIdentity(
            plan_sha256=approval.plan_sha256,
            step_sha256=checksum(plan.snapshot.payload.steps[number - 1].model_dump(mode="json")),
            row_index=row,
            step_number=number,
            revision=revision,
        )

    return item | {
        "grant": grant,
        "command": command,
        "step": step,
        "plan": plan,
        "approval": approval,
        "provider": provider,
        "path": path,
    }


@pytest.mark.parametrize(
    "mode",
    [
        "authorized",
        "missing-step",
        "missing-row",
        "missing-revision",
        "wrong-row",
        "wrong-revision",
        "wrong-step",
        "wrong-step-digest",
        "wrong-plan",
        "request-plan-mismatch",
        "wrong-fence",
        "peer",
        "other-step-ref",
        "subset-refs",
        "duplicates",
        "no-refs",
        "serial-disabled",
        "secret-disabled",
        "approval-revoked",
        "identity-disabled",
        "role-revoked",
        "expired",
        "missing-file",
        "missing-value",
    ],
)
def test_serial_secret_rpc_requires_current_full_identity_and_exact_step_references(
    serial_secret, tmp_path, mode, monkeypatch
):
    item = serial_secret
    with psycopg.connect(item["dsn"]) as db:
        db.execute("INSERT INTO runner_nodes VALUES ('peer','h',1000,536870912,100,100,100,5)")
    ca, gateway_ca, pairs = certificates(tmp_path)
    mapping = {
        hashlib.sha256(ssl.PEM_cert_to_DER_cert(pairs[cert][1].decode())).hexdigest(): node
        for cert, node in (("n1", "n"), ("n2", "peer"))
    }
    server, port = create_server(
        item["ledger"],
        "127.0.0.1:0",
        server_key=pairs["server"][0],
        server_chain=pairs["server"][1],
        runner_ca=ca,
        certificate_nodes=mapping,
        formal_enabled=True,
        published_job_nodes={"n", "peer"},
        runtime_secret_nodes=() if mode == "secret-disabled" else {"n", "peer"},
        serial_step_nodes=() if mode == "serial-disabled" else {"n", "peer"},
        secret_provider=item["provider"],
    )
    calls = []
    original = item["provider"]._entries

    def read():
        calls.append(1)
        return original()

    monkeypatch.setattr(item["provider"], "_entries", read)
    request = wire.ResolveRuntimeSecretsRequest(
        command_id=item["command"].command_id,
        fencing_token=item["grant"].fencing_token,
        plan_sha256=item["approval"].plan_sha256,
        references=[wire.RuntimeSecretReference(**ref) for ref in REFS[:2]],
        step=item["step"](),
    )
    if mode == "missing-step":
        request.ClearField("step")
    elif mode in ("missing-row", "missing-revision"):
        request.step.ClearField("row_index" if mode == "missing-row" else "revision")
    elif mode == "wrong-row":
        request.step.row_index = 1
    elif mode == "wrong-revision":
        request.step.revision = 1
    elif mode == "wrong-step":
        request.step.CopyFrom(item["step"](number=2))
    elif mode == "wrong-step-digest":
        request.step.step_sha256 = "0" * 64
    elif mode == "wrong-plan":
        request.plan_sha256 = request.step.plan_sha256 = "0" * 64
    elif mode == "request-plan-mismatch":
        request.plan_sha256 = "0" * 64
    elif mode == "wrong-fence":
        request.fencing_token += 1
    elif mode == "other-step-ref":
        request.references[0].CopyFrom(wire.RuntimeSecretReference(**REFS[2]))
    elif mode == "subset-refs":
        del request.references[1:]
    elif mode == "duplicates":
        request.references[1].CopyFrom(request.references[0])
    elif mode == "no-refs":
        del request.references[:]
    elif mode == "approval-revoked":
        item["membership"].replace_execution_approvals("p1", (item["single"],))
    elif mode == "identity-disabled":
        manage_identity(tmp_path / "members.json", "disable", "operator")
    elif mode == "role-revoked":
        item["membership"].change("p1", "admin", "operator", "operator", None)
    elif mode == "expired":
        with psycopg.connect(item["dsn"]) as db:
            db.execute("UPDATE resource_leases SET expires_at=now()-interval '1 second'")
    elif mode == "missing-file":
        item["path"].unlink()
    elif mode == "missing-value":
        entries = json.loads(item["path"].read_text())
        item["path"].write_text(json.dumps(entries[1:]))
    cert = "n2" if mode == "peer" else "n1"
    credentials = grpc.ssl_channel_credentials(gateway_ca, pairs[cert][0], pairs[cert][1])
    server.start()
    try:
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
            if mode == "authorized":
                response = stub.ResolveRuntimeSecrets(request, timeout=3)
                assert [s.value for s in response.secrets] == VALUES[:2]
                assert len(calls) == 1  # Two references share one protected file snapshot.
                with psycopg.connect(item["dsn"]) as db:
                    assert db.execute("SELECT count(*) FROM serial_step_receipts").fetchone() == (
                        0,
                    )
                permit = wire.AuthorizeSerialConnectionRequest(
                    command_id=request.command_id,
                    fencing_token=request.fencing_token,
                    step=request.step,
                )
                stub.AuthorizeSerialConnection(permit, timeout=3)
                stub.ConfirmSerialStep(
                    wire.ConfirmSerialStepRequest(
                        command_id=request.command_id,
                        fencing_token=request.fencing_token,
                        step=request.step,
                        succeeded=True,
                    ),
                    timeout=3,
                )
                with pytest.raises(grpc.RpcError):
                    stub.ResolveRuntimeSecrets(
                        request, timeout=3
                    )  # Old position cannot read again.
                request.step.CopyFrom(item["step"](number=2, revision=1))
                del request.references[:]
                request.references.append(wire.RuntimeSecretReference(**REFS[2]))
                assert stub.ResolveRuntimeSecrets(request, timeout=3).secrets[0].value == VALUES[2]
            else:
                with pytest.raises(grpc.RpcError) as error:
                    stub.ResolveRuntimeSecrets(request, timeout=3)
                assert error.value.code() in (
                    grpc.StatusCode.PERMISSION_DENIED,
                    grpc.StatusCode.INVALID_ARGUMENT,
                    grpc.StatusCode.NOT_FOUND,
                    grpc.StatusCode.FAILED_PRECONDITION,
                )
                assert all(value not in error.value.details() for value in VALUES)
                with psycopg.connect(item["dsn"]) as db:
                    assert db.execute("SELECT count(*) FROM serial_step_receipts").fetchone() == (
                        0,
                    )
    finally:
        server.stop(0).wait(timeout=3)
    with psycopg.connect(item["dsn"]) as db:
        persisted = db.execute("SELECT plan::text FROM dataset_execution_plans").fetchall()
        persisted += db.execute(
            "SELECT row_to_json(a)::text FROM project_execution_audit a"
        ).fetchall()
    assert all(value not in json.dumps(persisted) for value in VALUES)


def test_serial_secret_wire_budget_is_rejected_before_reservation(serial_reservation):
    item = serial_reservation
    refs = [{"secret_id": "🧪" * 124 + str(i).zfill(2), "version": 1} for i in range(32)]
    _, _, request = secret_plan(item, (refs, REFS[2:]))
    with pytest.raises(LeaseError, match="EXECUTION_PLAN_INVALID"):
        item["reserve"](request)
    assert reservation_tests.counts(item["dsn"]) == (0, 0, 0, 0)
