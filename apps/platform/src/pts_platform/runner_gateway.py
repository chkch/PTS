"""Authenticated internal transport for Runner registration and lease reconciliation."""

import argparse
import json
import os
import re
from collections.abc import Collection, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from threading import BoundedSemaphore, Event

import grpc
import psycopg
from google.protobuf.empty_pb2 import Empty
from pydantic import TypeAdapter, ValidationError

from pts_platform.http_spec.models import SecretRef, strict_json
from pts_platform.http_spec.runtime import runtime_secret_references
from pts_platform.leases import (
    LeaseError,
    LeaseKey,
    PostgresLeaseStore,
    RunnerLease,
    RunnerRegistration,
)
from pts_platform.leases.models import Id
from pts_platform.leases.plan import (
    PublishedDatasetExecutionPlan,
    StagedDatasetCommand,
    StagedSerialDatasetCommand,
)
from pts_platform.leases.serial_progress import SerialExecutionStep
from pts_platform.project_membership import (
    MemberCatalogUnavailable,
    PostgresProjectMembership,
    execution_member_roles,
)
from pts_platform.runner_identity import RunnerCertificates
from pts_platform.runner_proto import runner_pb2 as wire
from pts_platform.runner_proto import runner_pb2_grpc as rpc
from pts_platform.secrets import ProjectSecretProvider, SecretAccessDenied

PAGE_SIZE = 128
MAX_CONTROL_STREAMS = 16
CONTROL_POLL_SECONDS = 1.0
_LEASE_STATUS = {
    "RUNNER_UNAVAILABLE": grpc.StatusCode.PERMISSION_DENIED,
    "RUNNER_NOT_REGISTERED": grpc.StatusCode.FAILED_PRECONDITION,
    "RUNNER_LEASE_MISMATCH": grpc.StatusCode.PERMISSION_DENIED,
    "STALE_FENCE": grpc.StatusCode.FAILED_PRECONDITION,
    "DATASET_EXHAUSTION_MISMATCH": grpc.StatusCode.FAILED_PRECONDITION,
    "RUNNER_COMMAND_NOT_FOUND": grpc.StatusCode.NOT_FOUND,
    "RUNNER_COMMAND_STALE": grpc.StatusCode.FAILED_PRECONDITION,
    "PERMISSION_DENIED": grpc.StatusCode.PERMISSION_DENIED,
    "EXECUTION_NOT_APPROVED": grpc.StatusCode.PERMISSION_DENIED,
    "EXECUTION_PLAN_INVALID": grpc.StatusCode.FAILED_PRECONDITION,
    "SERIAL_STEP_CONFLICT": grpc.StatusCode.FAILED_PRECONDITION,
    "SERIAL_STEP_ALREADY_AUTHORIZED": grpc.StatusCode.FAILED_PRECONDITION,
    "SERIAL_STEP_NOT_AUTHORIZED": grpc.StatusCode.FAILED_PRECONDITION,
}
_NOTICE = {
    "reserved": wire.LEASE_NOTICE_TYPE_RESERVED,
    "closed": wire.LEASE_NOTICE_TYPE_CLOSED,
    "stop_requested": wire.LEASE_NOTICE_TYPE_STOP_REQUESTED,
}
_EXHAUSTION = {
    wire.DATASET_EXHAUSTION_UNSPECIFIED: None,
    wire.DATASET_EXHAUSTION_STOP_RUN: "stop_run",
    wire.DATASET_EXHAUSTION_STOP_CHAIN: "stop_chain",
}


@contextmanager
def _ledger_errors(context, *, fallback: str | None = None):
    try:
        yield
    except ValidationError:
        context.abort(grpc.StatusCode.INVALID_ARGUMENT, "INVALID_RUNNER_REQUEST")
    except LeaseError as exc:
        context.abort(_LEASE_STATUS.get(exc.code, grpc.StatusCode.INTERNAL), exc.code)
    except psycopg.Error:
        context.abort(grpc.StatusCode.UNAVAILABLE, "LEASE_STORE_UNAVAILABLE")
    except MemberCatalogUnavailable:
        context.abort(grpc.StatusCode.UNAVAILABLE, "MEMBER_CATALOG_UNAVAILABLE")
    except Exception:
        if fallback is None:
            raise
        context.abort(grpc.StatusCode.INTERNAL, fallback)


def _open_lease(lease: RunnerLease) -> wire.OpenLease:
    item = wire.OpenLease(
        key=wire.LeaseKey(**lease.key.model_dump()),
        fencing_token=lease.fencing_token,
        revision=lease.revision,
        stop_requested=lease.stop_requested,
    )
    item.expires_at.FromDatetime(lease.expires_at)
    return item


def _execution_step(step: wire.SerialStepIdentity) -> SerialExecutionStep:
    return SerialExecutionStep(
        plan_sha256=step.plan_sha256,
        row_index=step.row_index,
        step_number=step.step_number,
        step_sha256=step.step_sha256,
        revision=step.revision,
    )


class _Gateway(rpc.RunnerGatewayServicer):
    def __init__(
        self,
        store: PostgresLeaseStore,
        identities: RunnerCertificates,
        formal_enabled: bool,
        published_snapshot_test_nodes: Collection[str],
        published_job_nodes: Collection[str],
        runtime_secret_nodes: Collection[str],
        secret_provider: ProjectSecretProvider | None,
        serial_step_nodes: Collection[str],
    ):
        self._store = store
        self._identities = identities
        self._formal_enabled = formal_enabled
        self._published_snapshot_test_nodes = frozenset(published_snapshot_test_nodes)
        self._published_job_nodes = frozenset(published_job_nodes)
        self._runtime_secret_nodes = frozenset(runtime_secret_nodes)
        self._secret_provider = secret_provider
        self._serial_step_nodes = frozenset(serial_step_nodes)
        self._control_slots = BoundedSemaphore(MAX_CONTROL_STREAMS)

    def Register(self, request, context):
        node = self._identities.require_node(context)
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
        node = self._identities.require_node(context)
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
        node = self._identities.require_node(context)
        if (
            not request.HasField("key")
            or request.fencing_token <= 0
            or request.dataset_exhaustion not in _EXHAUSTION
        ):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "INVALID_STOP_CONFIRMATION")
        with _ledger_errors(context):
            key = LeaseKey(
                project_id=request.key.project_id,
                run_id=request.key.run_id,
                shard_id=request.key.shard_id,
                attempt=request.key.attempt,
            )
            self._store.confirm_runner_stopped(
                node, key, request.fencing_token, exhaustion=_EXHAUSTION[request.dataset_exhaustion]
            )
        return Empty()

    def AuthorizeConnection(self, request, context):
        node = self._identities.require_node(context)
        if not self._formal_enabled:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "FORMAL_PLAN_DISABLED")
        if (
            request.command_id <= 0
            or request.fencing_token <= 0
            or re.fullmatch(r"[0-9a-f]{64}", request.plan_sha256) is None
        ):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "INVALID_CONNECTION_AUTHORIZATION")
        with _ledger_errors(context, fallback="CONNECTION_AUTHORIZATION_FAILED"):
            self._store.recheck_staged_plan_command(
                node,
                request.command_id,
                request.fencing_token,
                plan_sha256=request.plan_sha256,
                allow_published=node
                in self._published_snapshot_test_nodes | self._published_job_nodes,
            )
        return Empty()

    def AuthorizeSerialConnection(self, request, context):
        node = self._identities.require_node(context)
        if not self._formal_enabled or node not in self._serial_step_nodes:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "SERIAL_STEP_DISABLED")
        if (
            request.command_id <= 0
            or request.fencing_token <= 0
            or not request.HasField("step")
            or not 1 <= request.step.step_number <= 100
            or re.fullmatch(r"[0-9a-f]{64}", request.step.plan_sha256) is None
            or re.fullmatch(r"[0-9a-f]{64}", request.step.step_sha256) is None
            or request.step.HasField("row_index") != request.step.HasField("revision")
            or request.step.row_index < 0
            or request.step.revision < 0
        ):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "INVALID_SERIAL_AUTHORIZATION")
        with _ledger_errors(context, fallback="SERIAL_AUTHORIZATION_FAILED"):
            if request.step.HasField("row_index"):
                self._store.authorize_serial_execution_step(
                    node,
                    request.command_id,
                    request.fencing_token,
                    step=_execution_step(request.step),
                )
            else:
                self._store.recheck_staged_serial_step(
                    node,
                    request.command_id,
                    request.fencing_token,
                    plan_sha256=request.step.plan_sha256,
                    step_number=request.step.step_number,
                    step_sha256=request.step.step_sha256,
                )
        return Empty()

    def ConfirmSerialStep(self, request, context):
        node = self._identities.require_node(context)
        if not self._formal_enabled or node not in self._serial_step_nodes:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "SERIAL_STEP_DISABLED")
        if (
            request.command_id <= 0
            or request.fencing_token <= 0
            or not request.HasField("step")
            or not request.HasField("succeeded")
            or not request.step.HasField("row_index")
            or not request.step.HasField("revision")
        ):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "INVALID_SERIAL_CONFIRMATION")
        with _ledger_errors(context, fallback="SERIAL_CONFIRMATION_FAILED"):
            progress = self._store.confirm_serial_execution_step(
                node,
                request.command_id,
                request.fencing_token,
                step=_execution_step(request.step),
                succeeded=request.succeeded,
            )
        return wire.SerialProgress(**progress.model_dump())

    def ResolveRuntimeSecrets(self, request, context):
        node = self._identities.require_node(context)
        if (
            not self._formal_enabled
            or node not in self._runtime_secret_nodes
            or self._secret_provider is None
        ):
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "RUNTIME_SECRETS_DISABLED")
        try:
            refs = tuple(
                SecretRef(secret_id=ref.secret_id, version=ref.version)
                for ref in request.references
            )
            if (
                not 1 <= len(refs) <= 64
                or len(set(refs)) != len(refs)
                or request.command_id <= 0
                or request.fencing_token <= 0
                or re.fullmatch(r"[0-9a-f]{64}", request.plan_sha256) is None
            ):
                raise ValueError
        except ValueError:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "INVALID_RUNTIME_SECRET_REQUEST")
        if request.HasField("step"):
            if node not in self._serial_step_nodes:
                context.abort(grpc.StatusCode.PERMISSION_DENIED, "SERIAL_STEP_DISABLED")
            if (
                not request.step.HasField("row_index")
                or not request.step.HasField("revision")
                or request.step.plan_sha256 != request.plan_sha256
            ):
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "INVALID_RUNTIME_SECRET_REQUEST")
            with _ledger_errors(context, fallback="RUNTIME_SECRET_AUTHORIZATION_FAILED"):
                checked = self._store.recheck_serial_execution_step(
                    node,
                    request.command_id,
                    request.fencing_token,
                    step=_execution_step(request.step),
                )
            actor, command = checked.actor_member_id, checked.command
            plan = command.submission.plan
            snapshot = plan.snapshot.payload.steps[request.step.step_number - 1].snapshot
            resolver = self._secret_provider.bind_serial(
                actor, plan, command.submission.environment, request.step.step_number
            )
        else:
            with _ledger_errors(context, fallback="RUNTIME_SECRET_AUTHORIZATION_FAILED"):
                actor, command = self._store.recheck_staged_plan_context(
                    node,
                    request.command_id,
                    request.fencing_token,
                    plan_sha256=request.plan_sha256,
                    allow_published=True,
                )
            plan = command.submission.plan
            if not isinstance(plan, PublishedDatasetExecutionPlan):
                context.abort(grpc.StatusCode.PERMISSION_DENIED, "SECRET_ACCESS_DENIED")
            snapshot = plan.snapshot
            resolver = self._secret_provider.bind(actor, plan, command.submission.environment)
        if set(refs) != runtime_secret_references(snapshot):
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "SECRET_ACCESS_DENIED")
        try:
            resolved = resolver.resolve_many(command.lease.key.project_id, refs)
            values = [(ref, resolved[ref]) for ref in refs]
        except SecretAccessDenied:
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "SECRET_ACCESS_DENIED")
        return wire.ResolveRuntimeSecretsResponse(
            secrets=[
                wire.ResolvedRuntimeSecret(
                    ref=wire.RuntimeSecretReference(**ref.model_dump()), value=value
                )
                for ref, value in values
            ]
        )

    def Connect(self, request_iterator, context):
        node = self._identities.require_node(context)
        if not self._control_slots.acquire(blocking=False):
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, "RUNNER_CONTROL_STREAM_LIMIT")
        try:
            ready = next(request_iterator, None)
            if ready is None or not ready.HasField("ready"):
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "RUNNER_CONTROL_READY_REQUIRED")
            dataset_capable = wire.RUNNER_CAPABILITY_DATASET_INPUT_V1 in ready.capabilities
            stop_capable = wire.RUNNER_CAPABILITY_STOP_REQUEST_V1 in ready.capabilities
            formal_capable = (
                self._formal_enabled and wire.RUNNER_CAPABILITY_FORMAL_PLAN_V1 in ready.capabilities
            )
            published_capable = (
                formal_capable
                and node in self._published_snapshot_test_nodes | self._published_job_nodes
                and wire.RUNNER_CAPABILITY_PUBLISHED_SNAPSHOT_V1 in ready.capabilities
            )
            secret_capable = (
                published_capable
                and node in self._runtime_secret_nodes
                and wire.RUNNER_CAPABILITY_RUNTIME_SECRETS_V1 in ready.capabilities
            )
            serial_capable = (
                published_capable
                and dataset_capable
                and stop_capable
                and node in self._serial_step_nodes
                and wire.RUNNER_CAPABILITY_SERIAL_PLAN_V1 in ready.capabilities
            )
            done = Event()
            if not context.add_callback(done.set):
                return
            with _ledger_errors(context):
                while not done.is_set():
                    commands = self._store.list_runner_commands(
                        node,
                        limit=1,
                        include_dataset_commands=dataset_capable,
                        include_stop_requests=stop_capable,
                    )
                    if formal_capable and not commands:
                        commands = self._store.list_staged_plan_commands(node, limit=1)
                    if published_capable and not commands:
                        published = self._store.next_published_snapshot_delivery(node)
                        if published is not None:
                            if (
                                node in self._published_snapshot_test_nodes
                                or secret_capable
                                or not runtime_secret_references(published.submission.plan.snapshot)
                            ):
                                commands = (published,)
                    if serial_capable and not commands:
                        serial = self._store.next_serial_plan_delivery(node)
                        if serial is not None and (
                            secret_capable
                            or not any(
                                runtime_secret_references(step.snapshot)
                                for step in serial.submission.plan.snapshot.payload.steps
                            )
                        ):
                            commands = (serial,)
                    if not commands:
                        done.wait(CONTROL_POLL_SECONDS)
                        continue
                    command = commands[0]
                    message = wire.RunnerCommand(
                        command_id=command.command_id,
                        notice_type=_NOTICE[command.event_type],
                        lease=_open_lease(command.lease),
                    )
                    if command.dataset_input is not None:
                        allocation = command.dataset_input.allocation
                        policy = command.dataset_input.read_policy
                        message.dataset_input.CopyFrom(
                            wire.DatasetInput(
                                ref=wire.DatasetReference(**allocation.dataset_ref.model_dump()),
                                start_row=allocation.start_row,
                                end_row=allocation.end_row,
                                read_policy=wire.DatasetReadPolicy(
                                    mode=policy.mode,
                                    exhaustion=policy.exhaustion,
                                    order=policy.order,
                                ),
                            )
                        )
                        if policy.seed is not None:
                            message.dataset_input.read_policy.seed = str(policy.seed)
                    formal = isinstance(command, (StagedDatasetCommand, StagedSerialDatasetCommand))
                    if isinstance(command, StagedSerialDatasetCommand):
                        submission = command.submission
                        authorization = submission.plan.authorization(
                            command.lease.key.project_id, submission.environment
                        )
                        message.serial_plan.CopyFrom(
                            wire.SerialFormalPlan(
                                plan_sha256=authorization.plan_sha256,
                                plan_json=submission.plan.model_dump_json().encode(),
                            )
                        )
                    elif formal:
                        submission = command.submission
                        authorization = submission.plan.authorization(
                            command.lease.key.project_id, submission.environment
                        )
                        message.formal_plan.CopyFrom(
                            wire.FormalPlan(
                                plan_sha256=authorization.plan_sha256,
                                target_origin=authorization.target_origins[0],
                                snapshot_json=submission.plan.snapshot.model_dump_json().encode(),
                            )
                        )
                    yield message
                    receipt = next(request_iterator, None)
                    if receipt is None:
                        return
                    if receipt.ack_command_id != command.command_id:
                        context.abort(
                            grpc.StatusCode.INVALID_ARGUMENT, "RUNNER_COMMAND_ACK_MISMATCH"
                        )
                    self._store.ack_runner_command(node, command.command_id, formal=formal)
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
    formal_enabled: bool = False,
    published_snapshot_test_nodes: Collection[str] = (),
    published_job_nodes: Collection[str] = (),
    runtime_secret_nodes: Collection[str] = (),
    secret_provider: ProjectSecretProvider | None = None,
    serial_step_nodes: Collection[str] = (),
) -> tuple[grpc.Server, int]:
    if runtime_secret_nodes and (
        not formal_enabled
        or secret_provider is None
        or not set(runtime_secret_nodes).issubset(published_job_nodes)
    ):
        raise ValueError("invalid runtime secret node configuration")
    if serial_step_nodes and (
        not formal_enabled or not set(serial_step_nodes).issubset(published_job_nodes)
    ):
        raise ValueError("invalid serial step node configuration")
    identities = RunnerCertificates(certificate_nodes)
    credentials = grpc.ssl_server_credentials(
        [(server_key, server_chain)], root_certificates=runner_ca, require_client_auth=True
    )
    server = grpc.server(
        ThreadPoolExecutor(max_workers=MAX_CONTROL_STREAMS + 8),
        options=(("grpc.max_receive_message_length", 16 * 1024),),
        maximum_concurrent_rpcs=MAX_CONTROL_STREAMS + 16,
    )
    rpc.add_RunnerGatewayServicer_to_server(
        _Gateway(
            store,
            identities,
            formal_enabled,
            published_snapshot_test_nodes,
            published_job_nodes,
            runtime_secret_nodes,
            secret_provider,
            serial_step_nodes,
        ),
        server,
    )
    port = server.add_secure_port(address, credentials)
    return server, port


def read_node_inventory(path: Path) -> tuple[str, ...]:
    with path.open("rb") as source:
        raw = source.read(64 * 1024 + 1)
    if len(raw) > 64 * 1024:
        raise ValueError("node inventory too large")
    nodes = TypeAdapter(tuple[Id, ...]).validate_python(strict_json(raw.decode()))
    if len(set(nodes)) != len(nodes):
        raise ValueError("duplicate node")
    return nodes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen", default="127.0.0.1:50051")
    parser.add_argument("--server-key", type=Path, required=True)
    parser.add_argument("--server-chain", type=Path, required=True)
    parser.add_argument("--runner-ca", type=Path, required=True)
    parser.add_argument("--certificate-nodes", type=Path, required=True)
    parser.add_argument("--enable-formal-plans", action="store_true")
    parser.add_argument("--published-http-nodes", type=Path)
    parser.add_argument("--runtime-secret-nodes", type=Path)
    parser.add_argument("--serial-step-nodes", type=Path)
    args = parser.parse_args()
    published_nodes = ()
    if args.published_http_nodes:
        try:
            if not args.enable_formal_plans:
                raise ValueError
            published_nodes = read_node_inventory(args.published_http_nodes)
        except (OSError, ValueError, RecursionError):
            parser.error("invalid published HTTP node configuration")
    catalog = None
    members_file = None
    if args.enable_formal_plans:
        members_file = os.getenv("PTS_PROJECT_MEMBERS_FILE")
        if not members_file:
            parser.error("--enable-formal-plans requires PTS_PROJECT_MEMBERS_FILE")
        try:
            execution_member_roles(members_file)
        except MemberCatalogUnavailable:
            parser.error("could not read PTS_PROJECT_MEMBERS_FILE")
        catalog = partial(execution_member_roles, members_file)
    runtime_nodes = ()
    secret_provider = None
    if args.runtime_secret_nodes:
        try:
            if not args.enable_formal_plans or not members_file:
                raise ValueError
            runtime_nodes = read_node_inventory(args.runtime_secret_nodes)
            if not set(runtime_nodes).issubset(published_nodes):
                raise ValueError
            if runtime_nodes:
                secret_provider = ProjectSecretProvider(
                    Path(os.environ["PTS_SECRETS_FILE"]),
                    Path(members_file),
                    PostgresProjectMembership(os.environ["PTS_POSTGRES_DSN"]),
                )
        except (OSError, ValueError, RecursionError, KeyError):
            parser.error("invalid runtime secret configuration")
    serial_nodes = ()
    if args.serial_step_nodes:
        try:
            serial_nodes = read_node_inventory(args.serial_step_nodes)
            if not args.enable_formal_plans or not set(serial_nodes).issubset(published_nodes):
                raise ValueError
        except (OSError, ValueError, RecursionError):
            parser.error("invalid serial step node configuration")
    server, _ = create_server(
        PostgresLeaseStore(os.environ["PTS_POSTGRES_DSN"], execution_members=catalog),
        args.listen,
        server_key=args.server_key.read_bytes(),
        server_chain=args.server_chain.read_bytes(),
        runner_ca=args.runner_ca.read_bytes(),
        certificate_nodes=json.loads(args.certificate_nodes.read_text(encoding="utf-8")),
        formal_enabled=args.enable_formal_plans,
        published_job_nodes=published_nodes,
        runtime_secret_nodes=runtime_nodes,
        secret_provider=secret_provider,
        serial_step_nodes=serial_nodes,
    )
    server.start()
    try:
        server.wait_for_termination()
    except KeyboardInterrupt:
        server.stop(5).wait()


if __name__ == "__main__":
    main()
