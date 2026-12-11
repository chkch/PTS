"""Authenticate Runner telemetry separately from the lease control plane."""

import argparse
import json
import os
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import clickhouse_connect
import grpc
import psycopg
from clickhouse_connect.driver.exceptions import Error as ClickHouseError
from pydantic import ValidationError

from pts_platform.ingest import (
    MAX_UPLOAD_BYTES,
    BatchKey,
    IngestError,
    IngestScope,
    TelemetryIngest,
)
from pts_platform.leases import LeaseError, LeaseKey, PostgresLeaseStore
from pts_platform.runner_identity import RunnerCertificates
from pts_platform.runner_proto import telemetry_pb2 as wire
from pts_platform.runner_proto import telemetry_pb2_grpc as rpc


class _TelemetryGateway(rpc.TelemetryGatewayServicer):
    def __init__(
        self, store: PostgresLeaseStore, ingest: TelemetryIngest, identities: RunnerCertificates
    ):
        self._store = store
        self._ingest = ingest
        self._identities = identities

    def Upload(self, request, context):
        node = self._identities.require_node(context)
        try:
            scope = IngestScope(
                project_id=request.project_id,
                run_id=request.run_id,
                workload_id=request.workload_id,
            )

            def authorize(keys: tuple[BatchKey, ...]) -> None:
                leases = {
                    LeaseKey(
                        project_id=key.project_id,
                        run_id=key.run_id,
                        shard_id=key.shard_id,
                        attempt=key.attempt,
                    )
                    for key in keys
                }
                self._store.authorize_runner_telemetry(
                    node,
                    scope.project_id,
                    scope.run_id,
                    {(lease.shard_id, lease.attempt) for lease in leases},
                )

            accepted = self._ingest.accept(
                scope, request.payload, encoding=request.encoding, authorize=authorize
            )
        except ValidationError:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "INVALID_TELEMETRY_REQUEST")
        except IngestError as error:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(error))
        except LeaseError:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "RUNNER_TELEMETRY_LEASE_MISMATCH")
        except (psycopg.Error, ClickHouseError):
            context.abort(grpc.StatusCode.UNAVAILABLE, "TELEMETRY_STORAGE_UNAVAILABLE")
        return wire.TelemetryUploadResponse(
            batches=[
                wire.TelemetryBatchAck(
                    shard_id=key.shard_id, attempt=key.attempt, sequence=key.sequence
                )
                for key in accepted
            ]
        )


def create_telemetry_server(
    store: PostgresLeaseStore,
    ingest: TelemetryIngest,
    address: str,
    *,
    server_key: bytes,
    server_chain: bytes,
    runner_ca: bytes,
    certificate_nodes: Mapping[str, str],
) -> tuple[grpc.Server, int]:
    identities = RunnerCertificates(certificate_nodes)
    credentials = grpc.ssl_server_credentials(
        [(server_key, server_chain)], root_certificates=runner_ca, require_client_auth=True
    )
    server = grpc.server(
        ThreadPoolExecutor(max_workers=4),
        options=(("grpc.max_receive_message_length", MAX_UPLOAD_BYTES + 4096),),
        maximum_concurrent_rpcs=8,
    )
    rpc.add_TelemetryGatewayServicer_to_server(_TelemetryGateway(store, ingest, identities), server)
    return server, server.add_secure_port(address, credentials)


class TelemetryUpload:
    """Adapt the remote gRPC upload to RunnerSpool's synchronous upload contract."""

    def __init__(self, channel: grpc.Channel, *, timeout: float = 10.0):
        self._stub = rpc.TelemetryGatewayStub(channel)
        self._timeout = timeout

    def __call__(
        self, scope: IngestScope, payload: bytes, /, *, encoding: str
    ) -> tuple[BatchKey, ...]:
        fields = scope.model_dump()
        response = self._stub.Upload(
            wire.TelemetryUploadRequest(**fields, payload=payload, encoding=encoding),
            timeout=self._timeout,
        )
        return tuple(
            BatchKey(**fields, shard_id=ack.shard_id, attempt=ack.attempt, sequence=ack.sequence)
            for ack in response.batches
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen", default="127.0.0.1:50052")
    parser.add_argument("--server-key", type=Path, required=True)
    parser.add_argument("--server-chain", type=Path, required=True)
    parser.add_argument("--runner-ca", type=Path, required=True)
    parser.add_argument("--certificate-nodes", type=Path, required=True)
    args = parser.parse_args()
    with clickhouse_connect.get_client(
        dsn=os.environ["PTS_CLICKHOUSE_DSN"], autogenerate_session_id=False, send_receive_timeout=15
    ) as client:
        server, _ = create_telemetry_server(
            PostgresLeaseStore(os.environ["PTS_POSTGRES_DSN"]),
            TelemetryIngest(client),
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
