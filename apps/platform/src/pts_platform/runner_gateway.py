"""Authenticated internal transport for Runner registration and lease reconciliation."""

import argparse
import json
import os
import re
import ssl
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from threading import BoundedSemaphore, Event

import grpc
import psycopg
from google.protobuf.empty_pb2 import Empty
from pydantic import TypeAdapter, ValidationError

from pts_platform.leases import (
    LeaseError,
    LeaseKey,
    PostgresLeaseStore,
    RunnerLease,
    RunnerRegistration,
)
from pts_platform.leases.models import Id
from pts_platform.runner_proto import runner_pb2 as wire
from pts_platform.runner_proto import runner_pb2_grpc as rpc

PAGE_SIZE = 128
MAX_CONTROL_STREAMS = 16
CONTROL_POLL_SECONDS = 1.0
_LEASE_STATUS = {
    "RUNNER_UNAVAILABLE": grpc.StatusCode.PERMISSION_DENIED,
    "RUNNER_NOT_REGISTERED": grpc.StatusCode.FAILED_PRECONDITION,
    "RUNNER_LEASE_MISMATCH": grpc.StatusCode.PERMISSION_DENIED,
    "STALE_FENCE": grpc.StatusCode.FAILED_PRECONDITION,
    "RUNNER_COMMAND_NOT_FOUND": grpc.StatusCode.NOT_FOUND,
}
_NOTICE = {"reserved": wire.LEASE_NOTICE_TYPE_RESERVED, "closed": wire.LEASE_NOTICE_TYPE_CLOSED}


@contextmanager
def _ledger_errors(context):
    try:
        yield
    except ValidationError:
        context.abort(grpc.StatusCode.INVALID_ARGUMENT, "INVALID_RUNNER_REQUEST")
    except LeaseError as exc:
        context.abort(_LEASE_STATUS.get(exc.code, grpc.StatusCode.INTERNAL), exc.code)
    except psycopg.Error:
        context.abort(grpc.StatusCode.UNAVAILABLE, "LEASE_STORE_UNAVAILABLE")


def _open_lease(lease: RunnerLease) -> wire.OpenLease:
    item = wire.OpenLease(
        key=wire.LeaseKey(**lease.key.model_dump()),
        fencing_token=lease.fencing_token,
        revision=lease.revision,
    )
    item.expires_at.FromDatetime(lease.expires_at)
    return item


class _Gateway(rpc.RunnerGatewayServicer):
    def __init__(self, store: PostgresLeaseStore, certificate_nodes: Mapping[str, str]):
        self._store = store
        self._certificate_nodes = certificate_nodes
        self._control_slots = BoundedSemaphore(MAX_CONTROL_STREAMS)

    def _node(self, context) -> str:
        certificates = context.auth_context().get("x509_pem_cert", ())
        if len(certificates) == 1:
            digest = sha256(ssl.PEM_cert_to_DER_cert(certificates[0].decode("ascii"))).hexdigest()
            node = self._certificate_nodes.get(digest)
            if node is not None:
                return node
        context.abort(grpc.StatusCode.UNAUTHENTICATED, "RUNNER_CERTIFICATE_NOT_MAPPED")

    def Register(self, request, context):
        node = self._node(context)
        if node != request.node_id:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "RUNNER_IDENTITY_MISMATCH")
        with _ledger_errors(context):
            registered = self._store.register_runner(
                RunnerRegistration(
                    node_id=node, node_name=request.node_name, agent_version=request.agent_version
                )
            )
        return wire.RegisterResponse(**registered.model_dump())

    def ListOpenLeases(self, request, context):
        node = self._node(context)
        if request.after_fencing_token < 0:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "INVALID_LEASE_CURSOR")
        with _ledger_errors(context):
            leases = self._store.reconcile_runner(
                node, after_fencing_token=request.after_fencing_token, limit=PAGE_SIZE + 1
            )
        response = wire.ListOpenLeasesResponse(
            leases=[_open_lease(lease) for lease in leases[:PAGE_SIZE]]
        )
        if len(leases) > PAGE_SIZE:
            response.next_after_fencing_token = leases[PAGE_SIZE - 1].fencing_token
        return response

    def ConfirmStopped(self, request, context):
        node = self._node(context)
        if not request.HasField("key") or request.fencing_token <= 0:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "INVALID_STOP_CONFIRMATION")
        with _ledger_errors(context):
            key = LeaseKey(
                project_id=request.key.project_id,
                run_id=request.key.run_id,
                shard_id=request.key.shard_id,
                attempt=request.key.attempt,
            )
            self._store.confirm_runner_stopped(node, key, request.fencing_token)
        return Empty()

    def Connect(self, request_iterator, context):
        node = self._node(context)
        if not self._control_slots.acquire(blocking=False):
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "RUNNER_CONTROL_STREAM_LIMIT")
        try:
            ready = next(request_iterator, None)
            if ready is None or not ready.HasField("ready"):
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "RUNNER_CONTROL_READY_REQUIRED")
            done = Event()
            if not context.add_callback(done.set):
                return
            with _ledger_errors(context):
                while not done.is_set():
                    commands = self._store.list_runner_commands(node, limit=1)
                    if not commands:
                        done.wait(CONTROL_POLL_SECONDS)
                        continue
                    command = commands[0]
                    yield wire.RunnerCommand(
                        command_id=command.command_id,
                        notice_type=_NOTICE[command.event_type],
                        lease=_open_lease(command.lease),
                    )
                    receipt = next(request_iterator, None)
                    if receipt is None:
                        return
                    if receipt.ack_command_id != command.command_id:
                        context.abort(
                            grpc.StatusCode.INVALID_ARGUMENT, "RUNNER_COMMAND_ACK_MISMATCH"
                        )
                    self._store.ack_runner_command(node, command.command_id)
        finally:
            self._control_slots.release()


def create_server(
    store: PostgresLeaseStore,
    address: str,
    *,
    server_key: bytes,
    server_chain: bytes,
    runner_ca: bytes,
    certificate_nodes: Mapping[str, str],
) -> tuple[grpc.Server, int]:
    nodes = dict(certificate_nodes)
    if not nodes or any(re.fullmatch(r"[0-9a-f]{64}", digest) is None for digest in nodes):
        raise ValueError("Expected lowercase SHA-256 certificate fingerprints")
    node_id = TypeAdapter(Id)
    for node in nodes.values():
        node_id.validate_python(node)

    credentials = grpc.ssl_server_credentials(
        [(server_key, server_chain)], root_certificates=runner_ca, require_client_auth=True
    )
    server = grpc.server(
        ThreadPoolExecutor(max_workers=MAX_CONTROL_STREAMS + 8),
        options=(("grpc.max_receive_message_length", 16 * 1024),),
        maximum_concurrent_rpcs=MAX_CONTROL_STREAMS + 16,
    )
    rpc.add_RunnerGatewayServicer_to_server(_Gateway(store, nodes), server)
    port = server.add_secure_port(address, credentials)
    return server, port


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen", default="127.0.0.1:50051")
    parser.add_argument("--server-key", type=Path, required=True)
    parser.add_argument("--server-chain", type=Path, required=True)
    parser.add_argument("--runner-ca", type=Path, required=True)
    parser.add_argument("--certificate-nodes", type=Path, required=True)
    args = parser.parse_args()
    server, _ = create_server(
        PostgresLeaseStore(os.environ["PTS_POSTGRES_DSN"]),
        args.listen,
        server_key=args.server_key.read_bytes(),
        server_chain=args.server_chain.read_bytes(),
        runner_ca=args.runner_ca.read_bytes(),
        certificate_nodes=json.loads(args.certificate_nodes.read_text(encoding="utf-8")),
    )
    server.start()
    try:
        server.wait_for_termination()
    except KeyboardInterrupt:
        server.stop(5).wait()


if __name__ == "__main__":
    main()
