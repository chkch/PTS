"""Full serial mTLS RPCs never fall back to the old metadata-only identity."""

import hashlib
import ssl

import grpc
import psycopg
import pytest
import test_serial_execution_progress as progress_tests
from pts_platform.runner_gateway import create_server
from pts_platform.runner_proto import runner_pb2 as wire
from pts_platform.runner_proto.runner_pb2_grpc import RunnerGatewayStub
from runner_tls import certificates

jobs = progress_tests.jobs
deployment = progress_tests.deployment
serial_reservation = progress_tests.serial_reservation
progress = progress_tests.progress


@pytest.mark.parametrize(
    "mode",
    [
        "authorized",
        "false-without-connection",
        "duplicate-permit",
        "conflicting-receipt",
        "success-without-permit",
        "missing-outcome",
        "row-missing",
        "revision-missing",
        "both-positions-missing",
        "row",
        "position",
        "revision",
        "plan",
        "digest",
        "fence",
        "peer",
        "expired",
        "approval-revoked",
        "disabled",
        "not-enabled-node",
        "negative-row",
        "negative-revision",
    ],
)
def test_full_serial_rpc_binds_current_position_and_idempotent_outcome(progress, tmp_path, mode):
    item = progress
    ca, gateway_ca, pairs = certificates(tmp_path)
    mapping = {
        hashlib.sha256(ssl.PEM_cert_to_DER_cert(pairs[cert][1].decode())).hexdigest(): node
        for cert, node in (("n1", "n"), ("n2", "peer"))
    }
    with psycopg.connect(item["dsn"]) as db:
        db.execute("INSERT INTO runner_nodes VALUES ('peer','h',1000,536870912,100,100,100,5)")
    server, port = create_server(
        item["ledger"],
        "127.0.0.1:0",
        server_key=pairs["server"][0],
        server_chain=pairs["server"][1],
        runner_ca=ca,
        certificate_nodes=mapping,
        formal_enabled=True,
        published_job_nodes={"n", "peer"},
        serial_step_nodes=()
        if mode == "disabled"
        else {"peer"}
        if mode == "not-enabled-node"
        else {"n", "peer"},
    )
    server.start()
    cert = "n2" if mode == "peer" else "n1"
    credentials = grpc.ssl_channel_credentials(gateway_ca, pairs[cert][0], pairs[cert][1])
    identity = wire.SerialStepIdentity(**item["step"]().model_dump(mode="json"))
    request = wire.AuthorizeSerialConnectionRequest(
        command_id=item["command"].command_id,
        fencing_token=item["grant"].fencing_token,
        step=identity,
    )
    if mode in ("row-missing", "both-positions-missing"):
        request.step.ClearField("row_index")
    if mode in ("revision-missing", "both-positions-missing"):
        request.step.ClearField("revision")
    if mode == "row":
        request.step.row_index = 1
    elif mode == "position":
        request.step.step_number = (
            2  # Same content/digest as position 1 is still a different identity.
        )
    elif mode == "revision":
        request.step.revision = 1
    elif mode == "plan":
        request.step.plan_sha256 = "0" * 64
    elif mode == "digest":
        request.step.step_sha256 = "0" * 64
    elif mode == "fence":
        request.fencing_token += 1
    elif mode == "negative-row":
        request.step.row_index = -1
    elif mode == "negative-revision":
        request.step.revision = -1
    elif mode == "expired":
        with psycopg.connect(item["dsn"]) as db:
            db.execute("UPDATE resource_leases SET expires_at=now()-interval '1 second'")
    elif mode == "approval-revoked":
        item["membership"].replace_execution_approvals("p1", (item["single"],))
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
            confirmation = wire.ConfirmSerialStepRequest(
                command_id=request.command_id,
                fencing_token=request.fencing_token,
                step=request.step,
                succeeded=True,
            )
            if mode in ("authorized", "conflicting-receipt"):
                stub.AuthorizeSerialConnection(request, timeout=3)
                state = stub.ConfirmSerialStep(confirmation, timeout=3)
                assert (state.row_index, state.step_number, state.revision) == (0, 2, 1)
                assert stub.ConfirmSerialStep(confirmation, timeout=3) == state
                if mode == "conflicting-receipt":
                    confirmation.succeeded = False
                    with pytest.raises(grpc.RpcError) as error:
                        stub.ConfirmSerialStep(confirmation, timeout=3)
                    assert error.value.code() == grpc.StatusCode.FAILED_PRECONDITION
            elif mode == "false-without-connection":
                confirmation.succeeded = False
                state = stub.ConfirmSerialStep(confirmation, timeout=3)
                assert (
                    state.row_index,
                    state.step_number,
                    state.revision,
                    state.failed_transactions,
                ) == (1, 1, 1, 1)
            elif mode == "duplicate-permit":
                stub.AuthorizeSerialConnection(request, timeout=3)
                with pytest.raises(grpc.RpcError) as error:
                    stub.AuthorizeSerialConnection(request, timeout=3)
                assert error.value.code() == grpc.StatusCode.FAILED_PRECONDITION
            elif mode in ("success-without-permit", "missing-outcome"):
                if mode == "missing-outcome":
                    confirmation.ClearField("succeeded")
                with pytest.raises(grpc.RpcError) as error:
                    stub.ConfirmSerialStep(confirmation, timeout=3)
                assert error.value.code() == (
                    grpc.StatusCode.INVALID_ARGUMENT
                    if mode == "missing-outcome"
                    else grpc.StatusCode.FAILED_PRECONDITION
                )
            else:
                with pytest.raises(grpc.RpcError) as error:
                    stub.AuthorizeSerialConnection(request, timeout=3)
                assert error.value.code() in (
                    grpc.StatusCode.PERMISSION_DENIED,
                    grpc.StatusCode.FAILED_PRECONDITION,
                    grpc.StatusCode.NOT_FOUND,
                    grpc.StatusCode.INVALID_ARGUMENT,
                )
                # A false completion may abort a row, so it needs every same
                # boundary even when no target connection was authorized.
                confirmation.succeeded = False
                with pytest.raises(grpc.RpcError) as error:
                    stub.ConfirmSerialStep(confirmation, timeout=3)
                assert error.value.code() in (
                    grpc.StatusCode.PERMISSION_DENIED,
                    grpc.StatusCode.FAILED_PRECONDITION,
                    grpc.StatusCode.NOT_FOUND,
                    grpc.StatusCode.INVALID_ARGUMENT,
                )
    finally:
        server.stop(0).wait(timeout=3)
    with psycopg.connect(item["dsn"]) as db:
        count = db.execute("SELECT count(*) FROM serial_step_receipts").fetchone()[0]
        assert count == int(
            mode
            in ("authorized", "false-without-connection", "duplicate-permit", "conflicting-receipt")
        )
        assert db.execute("SELECT status FROM resource_leases").fetchone() == ("active",)
