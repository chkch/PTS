"""Capability-gated delivery of the complete fixed serial plan over real mTLS/PG."""

import hashlib
import queue
import ssl

import grpc
import psycopg
import pytest
import test_serial_secret_rpc as secret_tests
from pts_platform.runner_gateway import create_server
from pts_platform.runner_proto import runner_pb2 as wire
from pts_platform.runner_proto.runner_pb2_grpc import RunnerGatewayStub
from runner_tls import certificates

jobs = secret_tests.jobs
deployment = secret_tests.deployment
serial_reservation = secret_tests.serial_reservation
serial_secret = secret_tests.serial_secret


@pytest.mark.parametrize(
    "mode",
    [
        "authorized",
        "plain",
        "legacy",
        "no-dataset",
        "no-stop",
        "no-formal",
        "no-published",
        "no-secret",
        "serial-disabled",
        "published-disabled",
        "secret-disabled",
        "formal-disabled",
        "approval-revoked",
        "role-revoked",
        "expired",
        "corrupt",
        "peer",
    ],
)
def test_serial_delivery_requires_exact_capabilities_and_current_authority(request, tmp_path, mode):
    item = request.getfixturevalue("serial_reservation" if mode == "plain" else "serial_secret")
    if mode == "plain":
        grant = item["reserve"]()
        assert item["ledger"].deliver_runner_command() == "delivered"
        (command,) = item["ledger"].list_staged_serial_commands("n")
        item = item | {"grant": grant, "command": command}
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
        formal_enabled=mode != "formal-disabled",
        published_job_nodes=()
        if mode in ("published-disabled", "formal-disabled")
        else {"n", "peer"},
        runtime_secret_nodes=()
        if mode in ("secret-disabled", "published-disabled", "formal-disabled", "plain")
        else {"n", "peer"},
        serial_step_nodes=()
        if mode in ("serial-disabled", "published-disabled", "formal-disabled")
        else {"n", "peer"},
        secret_provider=item.get("provider"),
    )
    caps = set(range(1, 7))
    missing = {
        "legacy": 6,
        "no-dataset": 1,
        "no-stop": 2,
        "no-formal": 3,
        "no-published": 4,
        "no-secret": 5,
    }
    caps.discard(5 if mode == "plain" else missing.get(mode))
    if mode == "approval-revoked":
        item["membership"].replace_execution_approvals("p1", (item["single"],))
    elif mode == "role-revoked":
        item["membership"].change("p1", "admin", "operator", "operator", None)
    elif mode in ("expired", "corrupt"):
        with psycopg.connect(item["dsn"]) as db:
            if mode == "expired":
                db.execute("UPDATE resource_leases SET expires_at=now()-interval '1 second'")
            else:
                db.execute("UPDATE dataset_execution_plans SET plan_sha256=%s", ("0" * 64,))
    server.start()
    outgoing = queue.Queue()
    outgoing.put(wire.RunnerEvent(ready={}, capabilities=sorted(caps)))

    def events():
        while (event := outgoing.get()) is not None:
            yield event

    cert = "n2" if mode == "peer" else "n1"
    credentials = grpc.ssl_channel_credentials(gateway_ca, pairs[cert][0], pairs[cert][1])
    stream = None
    try:
        with grpc.secure_channel(
            f"127.0.0.1:{port}",
            credentials,
            options=(("grpc.ssl_target_name_override", "localhost"),),
        ) as channel:
            stub = RunnerGatewayStub(channel)
            if mode == "peer":
                stub.Register(
                    wire.RegisterRequest(node_id="peer", node_name="peer", agent_version="test")
                )
            stream = stub.Connect(events(), timeout=1.5)
            if mode in ("authorized", "plain"):
                message = next(stream)
                assert message.command_id == item["command"].command_id
                assert not message.HasField("formal_plan")
                assert message.serial_plan.plan_sha256 == item["approval"].plan_sha256
                plan = item["plan"].model_validate_json(message.serial_plan.plan_json)
                assert plan == item["plan"]
                assert message.dataset_input.start_row == 0
                assert message.dataset_input.end_row == 2
                assert message.lease.fencing_token == item["grant"].fencing_token
                outgoing.put(wire.RunnerEvent(ack_command_id=message.command_id))
                outgoing.put(None)
                with pytest.raises(grpc.RpcError) as finished:
                    next(stream)
                assert finished.value.code() == grpc.StatusCode.DEADLINE_EXCEEDED
            else:
                with pytest.raises(grpc.RpcError) as caught:
                    next(stream)
                assert caught.value.code() in (
                    grpc.StatusCode.DEADLINE_EXCEEDED,
                    grpc.StatusCode.PERMISSION_DENIED,
                    grpc.StatusCode.FAILED_PRECONDITION,
                )
        with psycopg.connect(item["dsn"]) as db:
            assert db.execute("SELECT count(*) FROM serial_step_receipts").fetchone() == (0,)
            assert db.execute(
                "SELECT acknowledged_at IS NOT NULL FROM runner_commands"
            ).fetchone() == (mode in ("authorized", "plain"),)
    finally:
        outgoing.put(None)
        if stream is not None:
            stream.cancel()
        server.stop(0).wait()
