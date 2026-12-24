"""Atomic ledger operations for a trusted scheduler and reconciler."""

from collections.abc import Callable
from datetime import timedelta
from hashlib import sha256
from typing import Literal

import psycopg
from psycopg import Connection, IsolationLevel
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter

from pts_platform.datasets.allocation import DatasetExhausted, plan_unique
from pts_platform.datasets.models import Allocation, DatasetRef, ReadPolicy, ShardDemand
from pts_platform.execution_authorization import ExecutionAuthorization
from pts_platform.http_spec.assets import HttpDraftVersionError, HttpDraftVersionStore
from pts_platform.http_spec.models import checksum
from pts_platform.http_spec.scenarios import (
    HttpScenarioDraftVersionError,
    HttpScenarioDraftVersionStore,
    serial_execution_authorization,
)
from pts_platform.project_membership import (
    ExecutionDecision,
    PostgresProjectMembership,
    ProjectRole,
)
from pts_platform.version_storage import PostgresVersionRows, VersionTable

from .models import (
    MAX_BIGINT,
    AccountDemand,
    DatasetDemand,
    DatasetExhaustion,
    LeaseError,
    LeaseGrant,
    LeaseKey,
    OutboxEvent,
    RegisteredRunner,
    Renewal,
    ReservationRequest,
    Resources,
    RunnerCommand,
    RunnerCommandDatasetInput,
    RunnerLease,
    RunnerRegistration,
)
from .plan import (
    DatasetExecutionAdmission,
    DatasetExecutionAdmissionRequest,
    ExecutionPlanBinding,
    PublishedDatasetExecutionAdmission,
    PublishedDatasetExecutionPlan,
    PublishedDatasetExecutionSelection,
    SerialDatasetExecutionAdmission,
    SerialDatasetExecutionAdmissionRequest,
    SerialDatasetExecutionPlan,
    SerialDatasetExecutionSelection,
    SerialExecutionPlanBinding,
    SerialStepSelection,
    StagedDatasetCommand,
    StagedSerialDatasetCommand,
    StagedSerialStepIdentity,
)
from .serial_progress import MAX_SERIAL_PLAN_BYTES, MAX_SERIAL_ROWS, SerialProgressLedger

RECLAIM_BUFFER = timedelta(seconds=5)
_BOUND_SUBMISSION = TypeAdapter(
    DatasetExecutionAdmission | PublishedDatasetExecutionAdmission | SerialDatasetExecutionAdmission
)
_SHARD_MATCH = "project_id = %s AND run_id = %s AND shard_id = %s"
_LEASE_MATCH = f"{_SHARD_MATCH} AND attempt = %s"
_LOCK_SHARD = f"SELECT 1 FROM lease_shards WHERE {_SHARD_MATCH} FOR UPDATE"
_LATEST = f"""
    SELECT * FROM resource_leases WHERE {_SHARD_MATCH} ORDER BY attempt DESC LIMIT 1
"""
_LOOKUP = f"SELECT * FROM resource_leases WHERE {_LEASE_MATCH}"
_LOOKUP_LOCKED = f"{_LOOKUP} FOR UPDATE"
_USAGE = """
    SELECT
        coalesce(sum(cpu_millicores), 0) AS cpu_millicores,
        coalesce(sum(memory_bytes), 0) AS memory_bytes,
        coalesce(sum(file_descriptors), 0) AS file_descriptors,
        coalesce(sum(connections), 0) AS connections,
        coalesce(sum(bandwidth_mbps), 0) AS bandwidth_mbps,
        count(DISTINCT (project_id, run_id)) FILTER (
            WHERE (project_id, run_id) <> (%(project)s, %(run)s)
        ) AS other_runs
    FROM resource_leases
    WHERE host_id = %(host)s AND status = 'active'
"""


def _shard(key: LeaseKey) -> tuple[str, str, str]:
    return key.project_id, key.run_id, key.shard_id


def _lookup(conn: Connection[DictRow], key: LeaseKey, *, lock: bool = False) -> DictRow | None:
    return conn.execute(_LOOKUP_LOCKED if lock else _LOOKUP, (*_shard(key), key.attempt)).fetchone()


def _owned(conn: Connection[DictRow], key: LeaseKey, fence: int) -> DictRow:
    if type(fence) is not int or not 1 <= fence <= MAX_BIGINT:
        raise LeaseError("STALE_FENCE")
    row = _lookup(conn, key, lock=True)
    if row is None or row["fencing_token"] != fence:
        raise LeaseError("STALE_FENCE")
    return row


def _runner_lease(row: DictRow) -> RunnerLease:
    return RunnerLease(
        key=LeaseKey(
            project_id=row["project_id"],
            run_id=row["run_id"],
            shard_id=row["shard_id"],
            attempt=row["attempt"],
        ),
        fencing_token=row["fencing_token"],
        revision=row["revision"],
        expires_at=row["expires_at"],
        stop_requested=row.get("stop_requested", False),
    )


def _allocation(key: LeaseKey, row: DictRow) -> Allocation:
    return Allocation(
        run_id=key.run_id,
        shard_id=key.shard_id,
        start_row=row["start_row"],
        end_row=row["end_row"],
        dataset_ref=DatasetRef(
            project_id=row["project_id"],
            dataset_id=row["dataset_id"],
            version=row["version"],
            content_sha256=row["content_sha256"],
            schema_sha256=row["schema_sha256"],
        ),
    )


def _grant(conn: Connection[DictRow], row: DictRow) -> LeaseGrant:
    lease = _runner_lease(row)
    fence = lease.fencing_token
    interval = conn.execute(
        """
        SELECT project_id, dataset_id, version, content_sha256, schema_sha256, start_row, end_row
        FROM dataset_allocations WHERE fencing_token = %s
        """,
        (fence,),
    ).fetchone()
    account_ids = tuple(
        item["account_id"]
        for item in conn.execute(
            "SELECT account_id FROM account_leases WHERE fencing_token = %s ORDER BY account_id",
            (fence,),
        )
    )
    return LeaseGrant(
        **lease.model_dump(exclude={"stop_requested"}),
        node_id=row["node_id"],
        status=row["status"],
        allocation=_allocation(lease.key, interval) if interval is not None else None,
        account_ids=account_ids,
    )


def _runner_command(row: DictRow) -> RunnerCommand:
    lease = _runner_lease(row)
    return RunnerCommand(
        command_id=row["event_id"],
        event_type="reserved" if row["event_type"] == "formal_reserved" else row["event_type"],
        lease=lease,
        dataset_input=(
            RunnerCommandDatasetInput(
                allocation=_allocation(lease.key, row),
                read_policy=ReadPolicy.model_validate(row["read_policy"]),
            )
            if row["read_policy"] is not None
            else None
        ),
    )


def _check_capacity(budget: DictRow, used: DictRow, demand: Resources) -> None:
    if used["other_runs"] >= budget["max_active_runs"] or any(
        used[name] + amount > budget[name] for name, amount in demand.model_dump().items()
    ):
        raise LeaseError("INSUFFICIENT_RESOURCES")


def _reserve_capacity(conn: Connection[DictRow], request: ReservationRequest) -> str:
    host = conn.execute(
        """
        SELECT * FROM resource_host_budgets WHERE host_id = (
            SELECT host_id FROM runner_nodes WHERE node_id = %s
        ) FOR UPDATE
        """,
        (request.node_id,),
    ).fetchone()
    if host is None:
        raise LeaseError("RUNNER_UNAVAILABLE")
    node = conn.execute(
        "SELECT * FROM runner_nodes WHERE node_id = %s AND host_id = %s FOR UPDATE",
        (request.node_id, host["host_id"]),
    ).fetchone()
    if node is None:
        raise LeaseError("RUNNER_UNAVAILABLE")
    args = {
        "project": request.key.project_id,
        "run": request.key.run_id,
        "host": host["host_id"],
        "node": request.node_id,
    }
    host_used = conn.execute(_USAGE, args).fetchone()
    node_used = conn.execute(_USAGE + " AND node_id = %(node)s", args).fetchone()
    _check_capacity(host, host_used, request.resources)
    _check_capacity(node, node_used, request.resources)
    return host["host_id"]


def _allocate_rows(conn: Connection[DictRow], key: LeaseKey, demand: DatasetDemand) -> Allocation:
    ref = demand.metadata.ref
    identity = (key.project_id, ref.dataset_id, ref.version)
    if demand.read_policy is not None:
        # Scheduler demands carry metadata verified against the immutable parameter store.
        conn.execute(
            """
            INSERT INTO dataset_versions
                (project_id, dataset_id, version, content_sha256, schema_sha256, row_count)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (project_id, dataset_id, version) DO NOTHING
            """,
            (*identity, ref.content_sha256, ref.schema_sha256, demand.metadata.row_count),
        )
    version = conn.execute(
        """
        SELECT content_sha256, schema_sha256, row_count, next_row FROM dataset_versions
        WHERE (project_id, dataset_id, version) = (%s, %s, %s) FOR UPDATE
        """,
        identity,
    ).fetchone()
    if version is None or (
        version["content_sha256"],
        version["schema_sha256"],
        version["row_count"],
    ) != (ref.content_sha256, ref.schema_sha256, demand.metadata.row_count):
        raise LeaseError("DATASET_VERSION_MISMATCH")
    try:
        plan = plan_unique(
            demand.metadata,
            key.project_id,
            key.run_id,
            (ShardDemand(shard_id=key.shard_id, row_count=demand.rows),),
            version["next_row"],
        )
    except DatasetExhausted as error:
        raise LeaseError("DATASET_EXHAUSTED") from error
    conn.execute(
        """
        UPDATE dataset_versions SET next_row = %s
        WHERE (project_id, dataset_id, version) = (%s, %s, %s)
        """,
        (plan.next_cursor, *identity),
    )
    return plan.allocations[0]


def _claim_accounts(
    conn: Connection[DictRow], project: str, demand: AccountDemand
) -> tuple[str, ...]:
    scope = (project, demand.pool_id)
    pool = conn.execute(
        "SELECT 1 FROM account_pools WHERE (project_id, pool_id) = (%s, %s) FOR UPDATE",
        scope,
    ).fetchone()
    if pool is None:
        raise LeaseError("ACCOUNTS_UNAVAILABLE")
    accounts = tuple(
        row["account_id"]
        for row in conn.execute(
            """
            SELECT a.account_id FROM test_accounts a
            WHERE (a.project_id, a.pool_id) = (%s, %s)
              AND NOT EXISTS (
                  SELECT 1 FROM account_leases l
                  WHERE (l.project_id, l.account_id) = (a.project_id, a.account_id)
                    AND l.status IN ('held', 'quarantined')
              )
            ORDER BY a.account_id LIMIT %s
            """,
            (*scope, demand.count),
        )
    )
    if len(accounts) != demand.count:
        raise LeaseError("ACCOUNTS_UNAVAILABLE")
    return accounts


def _event(conn: Connection[DictRow], fence: int, event_type: str) -> None:
    conn.execute(
        "INSERT INTO outbox_events (fencing_token, event_type) VALUES (%s, %s)",
        (fence, event_type),
    )


def _lock_chain(conn: Connection[DictRow], project: str, chain_id: str) -> bool:
    chain = conn.execute(
        """
        SELECT stopped FROM scheduled_chains
        WHERE (project_id, chain_id) = (%s, %s) FOR UPDATE
        """,
        (project, chain_id),
    ).fetchone()
    return chain["stopped"]


def _register_run(conn: Connection[DictRow], key: LeaseKey, chain_id: str | None) -> None:
    chain_stopped = False
    if chain_id is not None:
        conn.execute(
            """
            INSERT INTO scheduled_chains (project_id, chain_id) VALUES (%s, %s)
            ON CONFLICT DO NOTHING
            """,
            (key.project_id, chain_id),
        )
        chain_stopped = _lock_chain(conn, key.project_id, chain_id)
    conn.execute(
        """
        INSERT INTO scheduled_runs (project_id, run_id, chain_id) VALUES (%s, %s, %s)
        ON CONFLICT DO NOTHING
        """,
        (key.project_id, key.run_id, chain_id),
    )
    run = conn.execute(
        """
        SELECT chain_id, stopped FROM scheduled_runs
        WHERE (project_id, run_id) = (%s, %s) FOR UPDATE
        """,
        (key.project_id, key.run_id),
    ).fetchone()
    if run["chain_id"] != chain_id:
        raise LeaseError("CHAIN_MEMBERSHIP_CONFLICT")
    if chain_stopped or run["stopped"]:
        raise LeaseError("SCOPE_STOPPED")


def _lock_completion_scope(conn: Connection[DictRow], key: LeaseKey) -> str | None:
    run = conn.execute(
        "SELECT chain_id FROM scheduled_runs WHERE (project_id, run_id) = (%s, %s)",
        (key.project_id, key.run_id),
    ).fetchone()
    if run is None:
        raise LeaseError("STALE_FENCE")
    chain_id = run["chain_id"]
    if chain_id is not None:
        _lock_chain(conn, key.project_id, chain_id)
    conn.execute(
        "SELECT 1 FROM scheduled_runs WHERE (project_id, run_id) = (%s, %s) FOR UPDATE",
        (key.project_id, key.run_id),
    )
    return chain_id


def _request_scope_stop(
    conn: Connection[DictRow], key: LeaseKey, chain_id: str | None, action: DatasetExhaustion
) -> None:
    stopped_chain = chain_id if action == "stop_chain" else None
    if stopped_chain is not None:
        conn.execute(
            "UPDATE scheduled_chains SET stopped = true WHERE (project_id, chain_id) = (%s, %s)",
            (key.project_id, stopped_chain),
        )
    else:
        conn.execute(
            "UPDATE scheduled_runs SET stopped = true WHERE (project_id, run_id) = (%s, %s)",
            (key.project_id, key.run_id),
        )
    conn.execute(
        """
        WITH pending AS (
            UPDATE resource_leases l SET stop_requested = true
            FROM scheduled_runs r
            WHERE (l.project_id, l.run_id) = (r.project_id, r.run_id)
              AND r.project_id = %s
              AND ((%s::text IS NULL AND r.run_id = %s) OR r.chain_id = %s)
              AND l.status = 'active' AND NOT l.stop_requested
            RETURNING l.fencing_token
        )
        INSERT INTO outbox_events (fencing_token, event_type)
        SELECT fencing_token, 'stop_requested' FROM pending
        """,
        (key.project_id, stopped_chain, key.run_id, stopped_chain),
    )


def _finish_lease(
    conn: Connection[DictRow],
    row: DictRow,
    *,
    stopped: bool,
    exhaustion: DatasetExhaustion | None = None,
) -> LeaseGrant:
    if row["status"] != "active":
        return _grant(conn, row)
    now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
    if not stopped and now < row["expires_at"] + RECLAIM_BUFFER:
        raise LeaseError("LEASE_NOT_RECLAIMABLE")
    fence = row["fencing_token"]
    updated = conn.execute(
        """
        UPDATE resource_leases SET status = %s, closed_at = %s, dataset_exhaustion = %s
        WHERE fencing_token = %s RETURNING *
        """,
        ("stopped" if stopped else "expired", now, exhaustion, fence),
    ).fetchone()
    conn.execute(
        "UPDATE account_leases SET status = 'quarantined' WHERE fencing_token = %s",
        (fence,),
    )
    _event(conn, fence, "closed")
    return _grant(conn, updated)


def _require_registered(conn: Connection[DictRow], runner_id: str) -> None:
    if (
        conn.execute(
            "SELECT 1 FROM runner_registrations WHERE node_id = %s", (runner_id,)
        ).fetchone()
        is None
    ):
        raise LeaseError("RUNNER_NOT_REGISTERED")


def _bound_submission(
    row: DictRow, key: LeaseKey, allocation: Allocation | None, policy: ReadPolicy
) -> tuple[DatasetExecutionAdmission | SerialDatasetExecutionAdmission, ExecutionAuthorization]:
    submission = _BOUND_SUBMISSION.validate_python(
        {"environment": row["environment"], "plan": row["plan"]}
    )
    auth = submission.plan.authorization(key.project_id, submission.environment)
    if (
        allocation is None
        or auth.plan_sha256 != row["plan_sha256"]
        or (
            isinstance(
                submission, (PublishedDatasetExecutionAdmission, SerialDatasetExecutionAdmission)
            )
            and checksum(row["plan"]) != auth.plan_sha256
        )
        or submission.plan.dataset.dataset_ref != allocation.dataset_ref
        or submission.plan.dataset.read_policy != policy
    ):
        raise LeaseError("EXECUTION_PLAN_INVALID")
    return submission, auth


def _require_command_deadline(conn: Connection[DictRow], row: DictRow) -> None:
    now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
    if row["expires_at"] <= now:
        raise LeaseError("RUNNER_COMMAND_NOT_FOUND")


def _serial_step_row(conn: Connection[DictRow], command_id: int) -> object:
    row = conn.execute(
        "SELECT identity FROM serial_step_identities WHERE command_id = %s", (command_id,)
    ).fetchone()
    return row["identity"] if row is not None else None


def _stage_runner_command(
    conn: Connection[DictRow], event: OutboxEvent, *, formal: bool = False
) -> None:
    if event.event_type != "reserved":
        conn.execute(
            """
            UPDATE runner_commands AS command SET superseded = true
            FROM outbox_events AS earlier
            WHERE command.event_id = earlier.event_id AND command.acknowledged_at IS NULL
              AND earlier.fencing_token = %s AND (
                  earlier.event_type IN ('reserved', 'formal_reserved')
                  OR (%s AND earlier.event_type = 'stop_requested')
              )
            """,
            (event.lease.fencing_token, event.event_type == "closed"),
        )
    conn.execute(
        """
        INSERT INTO runner_commands (event_id, node_id, formal) VALUES (%s, %s, %s)
        ON CONFLICT (event_id) DO NOTHING
        """,
        (event.event_id, event.lease.node_id, formal),
    )


class PostgresLeaseStore(SerialProgressLedger):
    """Each call owns its transaction. Use only with trusted control-plane inputs."""

    def __init__(
        self,
        dsn: str,
        *,
        execution_members: Callable[[], dict[str, dict[str, ProjectRole]]] | None = None,
    ):
        self._dsn = dsn
        self._execution_members = execution_members

    def _connect(self) -> Connection[DictRow]:
        conn = psycopg.connect(self._dsn, row_factory=dict_row)
        conn.isolation_level = IsolationLevel.READ_COMMITTED
        return conn

    def get(self, key: LeaseKey) -> LeaseGrant:
        with self._connect() as conn:
            row = _lookup(conn, key)
            if row is None:
                raise LeaseError("LEASE_NOT_FOUND")
            return _grant(conn, row)

    def deliver_next_event(
        self, consume: Callable[[Connection[DictRow], OutboxEvent], None]
    ) -> Literal["empty", "delivered", "discarded"]:
        """Deliver one due event to a trusted transactional PostgreSQL consumer.

        The callback writes through the supplied connection and leaves transaction control
        to this method. Its writes commit together with the event's completion record.
        """
        return self._deliver_event(consume, formal_enabled=False)

    def _deliver_event(
        self, consume: Callable[[Connection[DictRow], OutboxEvent], None], *, formal_enabled: bool
    ) -> Literal["empty", "delivered", "discarded"]:
        with self._connect() as conn:
            pending = conn.execute(
                """
                SELECT e.event_id, e.fencing_token, e.event_type, l.project_id
                FROM outbox_events e JOIN resource_leases l USING (fencing_token)
                WHERE e.completed_at IS NULL AND e.available_at <= statement_timestamp()
                  AND (%s OR e.event_type <> 'formal_reserved')
                ORDER BY e.available_at, e.event_id LIMIT 1 FOR UPDATE OF e SKIP LOCKED
                """,
                (formal_enabled,),
            ).fetchone()
            if pending is None:
                return "empty"

            event_id = pending["event_id"]
            formal = pending["event_type"] == "formal_reserved"
            if formal:
                PostgresProjectMembership.lock_project(conn, pending["project_id"])
            row = conn.execute(
                "SELECT * FROM resource_leases WHERE fencing_token = %s FOR UPDATE",
                (pending["fencing_token"],),
            ).fetchone()
            event = OutboxEvent(
                event_id=event_id,
                event_type="reserved" if formal else pending["event_type"],
                lease=_grant(conn, row),
            )
            if event.event_type == "reserved":
                now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
                eligible = (
                    event.lease.status == "active"
                    and event.lease.expires_at > now
                    and not row["stop_requested"]
                )
            elif event.event_type == "stop_requested":
                eligible = event.lease.status == "active"
            else:
                eligible = event.lease.status in ("stopped", "expired")

            try:
                if eligible:
                    with conn.transaction():
                        if formal:
                            eligible = self._stage_formal_command(conn, event)
                        else:
                            consume(conn, event)
            except Exception as error:
                conn.execute(
                    """
                    UPDATE outbox_events SET available_at = clock_timestamp() + interval '5 sec'
                    WHERE event_id = %s
                    """,
                    (event_id,),
                )
                failure = error
            else:
                outcome = "delivered" if eligible else "discarded"
                conn.execute(
                    """
                    UPDATE outbox_events SET completed_at = clock_timestamp(), outcome = %s
                    WHERE event_id = %s
                    """,
                    (outcome, event_id),
                )
                return outcome
        raise failure

    def deliver_runner_command(self) -> Literal["empty", "delivered", "discarded"]:
        """Stage the next due lease notification in the Outbox transaction."""
        return self._deliver_event(
            _stage_runner_command, formal_enabled=self._execution_members is not None
        )

    def _execution_decision(
        self, conn: Connection[DictRow], project: str, actor: str, auth: ExecutionAuthorization
    ) -> ExecutionDecision:
        catalog = self._execution_members() if self._execution_members is not None else {}
        if actor not in catalog:
            return "permission_denied"
        return PostgresProjectMembership.execution_decision(
            conn,
            project,
            actor,
            catalog[actor].get(project),
            PostgresProjectMembership.execution_approved(conn, project, auth),
        )

    def _stage_formal_command(self, conn: Connection[DictRow], event: OutboxEvent) -> bool:
        lease = event.lease
        fence = lease.fencing_token
        row = conn.execute(
            """
            SELECT p.*, d.read_policy FROM dataset_execution_plans p
            JOIN dataset_allocations d USING (fencing_token)
            WHERE p.fencing_token = %s
            """,
            (fence,),
        ).fetchone()
        if row is None:
            raise LeaseError("EXECUTION_PLAN_INVALID")
        decision: ExecutionDecision = "execution_plan_invalid"
        try:
            submission, auth = _bound_submission(
                row, lease.key, lease.allocation, ReadPolicy.model_validate(row["read_policy"])
            )
        except (ValueError, LeaseError):
            pass
        else:
            decision = self._execution_decision(
                conn, lease.key.project_id, row["actor_member_id"], auth
            )
        PostgresProjectMembership.audit_execution(
            conn,
            lease.key.project_id,
            row["actor_member_id"],
            row["environment"],
            row["plan_sha256"],
            decision,
            "staging",
            fence,
        )
        if decision != "authorized":
            return False
        _stage_runner_command(conn, event, formal=True)
        if isinstance(submission, SerialDatasetExecutionAdmission):
            self._initialize_serial_progress(conn, event.event_id, lease.allocation.start_row)
        return True

    def list_runner_commands(
        self,
        runner_id: str,
        *,
        limit: int = 128,
        include_dataset_commands: bool = True,
        include_stop_requests: bool = True,
    ) -> tuple[RunnerCommand, ...]:
        """Read due, unacknowledged notifications as the registered target Runner."""
        with self._connect() as conn:
            rows = self._pending_commands(
                conn, runner_id, limit, include_dataset_commands, include_stop_requests
            )
        return tuple(_runner_command(row) for row in rows)

    def list_staged_plan_commands(
        self, runner_id: str, *, limit: int = 128, include_published: bool = False
    ) -> tuple[StagedDatasetCommand, ...]:
        """Read formal plans for the authenticated target node.

        Published snapshots are available by opt-in for trusted internal inspection.
        """
        with self._connect() as conn:
            rows = self._pending_commands(
                conn,
                runner_id,
                limit,
                True,
                False,
                formal=True,
                published=None if include_published else False,
            )
        commands = []
        for row in rows:
            command = _runner_command(row)
            assert command.dataset_input is not None
            submission, _ = _bound_submission(
                row,
                command.lease.key,
                command.dataset_input.allocation,
                command.dataset_input.read_policy,
            )
            commands.append(StagedDatasetCommand(**command.model_dump(), submission=submission))
        return tuple(commands)

    def list_staged_serial_commands(
        self, runner_id: str, *, limit: int = 128
    ) -> tuple[StagedSerialDatasetCommand, ...]:
        """Trusted internal inspection only; never exposes serial inputs to old delivery."""
        with self._connect() as conn:
            rows = self._pending_commands(
                conn,
                runner_id,
                limit,
                True,
                False,
                formal=True,
                published=None,
                serial=True,
            )
        commands = []
        for row in rows:
            command = _runner_command(row)
            assert command.dataset_input is not None
            submission, _ = _bound_submission(
                row,
                command.lease.key,
                command.dataset_input.allocation,
                command.dataset_input.read_policy,
            )
            if not isinstance(submission, SerialDatasetExecutionAdmission):
                raise LeaseError("EXECUTION_PLAN_INVALID")
            commands.append(
                StagedSerialDatasetCommand(**command.model_dump(), submission=submission)
            )
        return tuple(commands)

    def next_published_snapshot_delivery(self, runner_id: str) -> StagedDatasetCommand | None:
        """Revalidate the next published command for an explicitly enabled node."""
        return self._next_snapshot_delivery(runner_id, serial=False)

    def next_serial_plan_delivery(self, runner_id: str) -> StagedSerialDatasetCommand | None:
        """Revalidate a complete serial command for an explicitly capable node."""
        return self._next_snapshot_delivery(runner_id, serial=True)

    def _next_snapshot_delivery(
        self, runner_id: str, *, serial: bool
    ) -> StagedDatasetCommand | StagedSerialDatasetCommand | None:
        with self._connect() as conn:
            rows = self._pending_commands(
                conn,
                runner_id,
                1,
                True,
                False,
                formal=True,
                published=None if serial else True,
                serial=serial,
            )
            if not rows:
                return None
            candidate = rows[0]
            project = candidate["project_id"]
            fence = candidate["fencing_token"]
            PostgresProjectMembership.lock_project(conn, project)
            conn.execute(
                "SELECT 1 FROM resource_leases WHERE fencing_token = %s FOR UPDATE", (fence,)
            ).fetchone()
            rows = self._pending_commands(
                conn,
                runner_id,
                1,
                True,
                False,
                formal=True,
                command_id=candidate["event_id"],
                published=None if serial else True,
                serial=serial,
            )
            if not rows or rows[0]["fencing_token"] != fence or rows[0]["project_id"] != project:
                return None
            row = rows[0]
            try:
                command = _runner_command(row)
                if command.dataset_input is None:
                    raise LeaseError("EXECUTION_PLAN_INVALID")
                submission, auth = _bound_submission(
                    row,
                    command.lease.key,
                    command.dataset_input.allocation,
                    command.dataset_input.read_policy,
                )
                if not isinstance(
                    submission,
                    SerialDatasetExecutionAdmission
                    if serial
                    else PublishedDatasetExecutionAdmission,
                ):
                    raise LeaseError("EXECUTION_PLAN_INVALID")
            except ValueError:
                raise LeaseError("EXECUTION_PLAN_INVALID") from None
            decision = self._execution_decision(conn, project, row["actor_member_id"], auth)
            if decision != "authorized":
                raise LeaseError(decision.upper())
            now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
            if row["expires_at"] <= now:
                return None
            model = StagedSerialDatasetCommand if serial else StagedDatasetCommand
            return model(**command.model_dump(), submission=submission)

    def recheck_staged_plan_command(
        self,
        runner_id: str,
        command_id: int,
        fencing_token: int,
        *,
        plan_sha256: str | None = None,
        allow_published: bool = False,
    ) -> StagedDatasetCommand:
        return self.recheck_staged_plan_context(
            runner_id,
            command_id,
            fencing_token,
            plan_sha256=plan_sha256,
            allow_published=allow_published,
        )[1]

    def recheck_staged_plan_context(
        self,
        runner_id: str,
        command_id: int,
        fencing_token: int,
        *,
        plan_sha256: str | None = None,
        allow_published: bool = False,
    ) -> tuple[str, StagedDatasetCommand]:
        """Reauthorize a staged command under the caller's trusted node policy."""
        with self._connect() as conn:
            row = self._locked_staged_plan(
                conn,
                runner_id,
                command_id,
                fencing_token,
                allow_published=allow_published and plan_sha256 is not None,
            )
            project_id = row["project_id"]
            decision: ExecutionDecision = "execution_plan_invalid"
            staged = None
            try:
                command = _runner_command(row)
                if command.dataset_input is None or (
                    plan_sha256 is not None and row["plan_sha256"] != plan_sha256
                ):
                    raise LeaseError("EXECUTION_PLAN_INVALID")
                submission, auth = _bound_submission(
                    row,
                    command.lease.key,
                    command.dataset_input.allocation,
                    command.dataset_input.read_policy,
                )
                staged = StagedDatasetCommand(**command.model_dump(), submission=submission)
            except (ValueError, LeaseError):
                pass
            else:
                decision = self._execution_decision(conn, project_id, row["actor_member_id"], auth)
            PostgresProjectMembership.audit_execution(
                conn,
                project_id,
                row["actor_member_id"],
                row["environment"],
                row["plan_sha256"],
                decision,
                "connection",
                fencing_token,
            )
            if decision == "authorized":
                _require_command_deadline(conn, row)
        if decision != "authorized":
            raise LeaseError(decision.upper())
        assert staged is not None
        return row["actor_member_id"], staged

    def _locked_staged_plan(
        self,
        conn: Connection[DictRow],
        runner_id: str,
        command_id: int,
        fencing_token: int,
        *,
        allow_published: bool,
        lock_command: bool = False,
        serial: bool = False,
    ) -> DictRow:
        if any(
            type(value) is not int or not 1 <= value <= MAX_BIGINT
            for value in (command_id, fencing_token)
        ):
            raise LeaseError("RUNNER_COMMAND_NOT_FOUND")
        project = conn.execute(
            """
            SELECT project_id FROM resource_leases WHERE fencing_token = %s AND node_id = %s
            """,
            (fencing_token, runner_id),
        ).fetchone()
        if project is None:
            raise LeaseError("RUNNER_COMMAND_NOT_FOUND")
        project_id = project["project_id"]
        PostgresProjectMembership.lock_project(conn, project_id)
        conn.execute(
            "SELECT 1 FROM resource_leases WHERE fencing_token = %s FOR UPDATE",
            (fencing_token,),
        ).fetchone()
        if lock_command:
            # Formal ACK updates the command independently of the lease row.
            conn.execute(
                """
                SELECT 1 FROM runner_commands c JOIN outbox_events e USING (event_id)
                WHERE c.event_id = %s AND c.node_id = %s AND e.fencing_token = %s
                FOR UPDATE OF c
                """,
                (command_id, runner_id, fencing_token),
            ).fetchone()
        rows = self._pending_commands(
            conn,
            runner_id,
            1,
            True,
            False,
            formal=True,
            command_id=command_id,
            published=None if allow_published else False,
            serial=serial,
        )
        if (
            not rows
            or rows[0]["fencing_token"] != fencing_token
            or rows[0]["project_id"] != project_id
            or rows[0]["plan"] is None
        ):
            raise LeaseError("RUNNER_COMMAND_NOT_FOUND")
        return rows[0]

    def stage_serial_step_identity(
        self,
        runner_id: str,
        command_id: int,
        fencing_token: int,
        *,
        scenario_id: str,
        version: int,
        content_sha256: str,
        snapshot_digest: str,
        step_number: int,
    ) -> StagedSerialStepIdentity:
        """Bind metadata to an existing staged command using the fixed scenario store."""
        try:
            selection = SerialStepSelection(
                scenario_id=scenario_id,
                version=version,
                content_sha256=content_sha256,
                snapshot_digest=snapshot_digest,
                step_number=step_number,
            )
        except ValueError:
            raise LeaseError("EXECUTION_PLAN_INVALID") from None
        with self._connect() as conn:
            command = self._locked_staged_plan(
                conn, runner_id, command_id, fencing_token, allow_published=True, lock_command=True
            )
            identity = self._serial_step_identity(conn, command, runner_id, selection)
            data = identity.model_dump(mode="json")
            inserted = conn.execute(
                """
                INSERT INTO serial_step_identities (command_id, identity) VALUES (%s, %s)
                ON CONFLICT (command_id) DO NOTHING RETURNING command_id
                """,
                (command_id, Jsonb(data)),
            ).fetchone()
            if inserted is None:
                stored = _serial_step_row(conn, command_id)
                if stored != data:
                    raise LeaseError("EXECUTION_PLAN_INVALID")
            _require_command_deadline(conn, command)
            return identity

    def recheck_staged_serial_step(
        self,
        runner_id: str,
        command_id: int,
        fencing_token: int,
        *,
        plan_sha256: str,
        step_number: int,
        step_sha256: str,
    ) -> StagedSerialStepIdentity:
        """Read and verify persisted metadata for the exact requested step."""
        with self._connect() as conn:
            command = self._locked_staged_plan(
                conn, runner_id, command_id, fencing_token, allow_published=True, lock_command=True
            )
            stored = _serial_step_row(conn, command_id)
            try:
                identity = StagedSerialStepIdentity.model_validate(stored)
            except ValueError:
                raise LeaseError("EXECUTION_PLAN_INVALID") from None
            if (
                type(step_number) is not int
                or identity.step_number != step_number
                or identity.step_sha256 != step_sha256
                or identity.plan_sha256 != plan_sha256
            ):
                raise LeaseError("EXECUTION_PLAN_INVALID")
            verified = self._serial_step_identity(conn, command, runner_id, identity)
            if stored != verified.model_dump(mode="json"):
                raise LeaseError("EXECUTION_PLAN_INVALID")
            _require_command_deadline(conn, command)
            return verified

    def _serial_step_identity(
        self,
        conn: Connection[DictRow],
        row: DictRow,
        runner_id: str,
        selection: SerialStepSelection,
    ) -> StagedSerialStepIdentity:
        project_id = row["project_id"]
        actor = row["actor_member_id"]
        if "\x00" in selection.scenario_id or selection.version >= 10**128:
            raise LeaseError("EXECUTION_PLAN_INVALID")
        scenarios = HttpScenarioDraftVersionStore(
            PostgresVersionRows(self._dsn, VersionTable.HTTP_SCENARIO_DRAFT, read_connection=conn),
            self._http_drafts(conn),
        )
        try:
            command = _runner_command(row)
            if command.dataset_input is None:
                raise LeaseError("EXECUTION_PLAN_INVALID")
            submission, single_auth = _bound_submission(
                row,
                command.lease.key,
                command.dataset_input.allocation,
                command.dataset_input.read_policy,
            )
            snapshot = scenarios.snapshot(
                project_id, selection.scenario_id, selection.version, selection.content_sha256
            )
            if (
                snapshot.digest != selection.snapshot_digest
                or selection.step_number > len(snapshot.payload.steps)
                or not isinstance(submission, PublishedDatasetExecutionAdmission)
            ):
                raise LeaseError("EXECUTION_PLAN_INVALID")
            step = snapshot.payload.steps[selection.step_number - 1]
            if step.snapshot != submission.plan.snapshot:
                raise LeaseError("EXECUTION_PLAN_INVALID")
            serial_auth = serial_execution_authorization(snapshot, submission.environment)
        except HttpScenarioDraftVersionError as exc:
            raise LeaseError(str(exc)) from None
        except ValueError:
            raise LeaseError("EXECUTION_PLAN_INVALID") from None
        for auth in (single_auth, serial_auth):
            decision = self._execution_decision(conn, project_id, actor, auth)
            if decision != "authorized":
                raise LeaseError(decision.upper())
        return StagedSerialStepIdentity(
            **selection.model_dump(include=set(SerialStepSelection.model_fields)),
            project_id=project_id,
            environment=submission.environment,
            node_id=runner_id,
            command_id=command.command_id,
            fencing_token=command.lease.fencing_token,
            actor_member_id=actor,
            command_plan_sha256=single_auth.plan_sha256,
            plan_sha256=serial_auth.plan_sha256,
            step_sha256=checksum(step.model_dump(mode="json")),
        )

    def _pending_commands(
        self,
        conn: Connection[DictRow],
        runner_id: str,
        limit: int,
        include_dataset_commands: bool,
        include_stop_requests: bool,
        *,
        formal: bool = False,
        command_id: int | None = None,
        published: bool | None = False,
        serial: bool = False,
    ) -> list[DictRow]:
        _require_registered(conn, runner_id)
        return conn.execute(
            """
            SELECT e.event_id, e.event_type, l.project_id, l.run_id, l.shard_id,
                   l.attempt, l.fencing_token, l.revision, l.expires_at,
                   d.dataset_id, d.version, d.content_sha256, d.schema_sha256,
                   d.start_row, d.end_row, d.read_policy, p.environment, p.plan_sha256, p.plan,
                   p.actor_member_id
            FROM runner_commands c
            JOIN outbox_events e ON e.event_id = c.event_id
            JOIN resource_leases l
                ON l.fencing_token = e.fencing_token AND l.node_id = c.node_id
            LEFT JOIN dataset_allocations d
                ON d.fencing_token = l.fencing_token
                AND e.event_type IN ('reserved', 'formal_reserved')
                AND d.read_policy IS NOT NULL
            LEFT JOIN dataset_execution_plans p
                ON c.formal AND p.fencing_token = l.fencing_token
            WHERE c.node_id = %s AND c.formal = %s
              AND c.acknowledged_at IS NULL AND NOT c.superseded
              AND (coalesce(p.plan ->> 'kind', '') = 'serial') = %s
              AND (%s::bigint IS NULL OR c.event_id = %s)
              AND (%s OR d.read_policy IS NULL)
              AND (%s::boolean IS NULL
                   OR coalesce((p.plan #> '{snapshot,payload}') ? 'publication', false) = %s)
              AND (
                e.event_type = 'closed'
                OR (e.event_type = 'stop_requested' AND %s AND l.status = 'active')
                OR (e.event_type IN ('reserved', 'formal_reserved') AND l.status = 'active'
                    AND NOT l.stop_requested AND l.expires_at > statement_timestamp())
              )
            ORDER BY c.event_id LIMIT %s
            """,
            (
                runner_id,
                formal,
                serial,
                command_id,
                command_id,
                include_dataset_commands,
                published,
                published,
                include_stop_requests,
                limit,
            ),
        ).fetchall()

    def ack_runner_command(self, runner_id: str, command_id: int, *, formal: bool = False) -> None:
        """Record receipt without modifying the lease or releasing any capacity."""
        if type(command_id) is not int or not 1 <= command_id <= MAX_BIGINT:
            raise LeaseError("RUNNER_COMMAND_NOT_FOUND")
        with self._connect() as conn:
            _require_registered(conn, runner_id)
            # Serialize the first dataset ACK with renewals, stops and command staging.
            dataset_lease = conn.execute(
                """
                SELECT l.status, l.expires_at, l.stop_requested, l.dataset_exhaustion
                FROM runner_commands c
                JOIN outbox_events e ON e.event_id = c.event_id
                JOIN resource_leases l
                    ON l.fencing_token = e.fencing_token AND l.node_id = c.node_id
                JOIN dataset_allocations d
                    ON d.fencing_token = l.fencing_token AND d.read_policy IS NOT NULL
                WHERE c.event_id = %s AND c.node_id = %s AND NOT %s AND e.event_type = 'reserved'
                FOR UPDATE OF l
                """,
                (command_id, runner_id, formal),
            ).fetchone()
            active_deadline = (
                dataset_lease["expires_at"]
                if dataset_lease and dataset_lease["status"] == "active"
                else None
            )
            # A proven completion or cancellation can overtake an in-flight receipt.
            lease_stopping = dataset_lease and (
                dataset_lease["stop_requested"] or dataset_lease["dataset_exhaustion"] is not None
            )
            row = conn.execute(
                """
                UPDATE runner_commands
                SET acknowledged_at = coalesce(acknowledged_at, clock_timestamp())
                WHERE event_id = %s AND node_id = %s AND formal = %s
                  AND (%s OR acknowledged_at IS NOT NULL
                       OR (NOT superseded AND %s > clock_timestamp()))
                RETURNING event_id
                """,
                (
                    command_id,
                    runner_id,
                    formal,
                    dataset_lease is None or lease_stopping,
                    active_deadline,
                ),
            ).fetchone()
            if row is None:
                if dataset_lease is not None:
                    raise LeaseError("RUNNER_COMMAND_STALE")
                raise LeaseError("RUNNER_COMMAND_NOT_FOUND")

    def register_runner(self, registration: RunnerRegistration) -> RegisteredRunner:
        """Register a node already provisioned by the trusted control plane."""
        with self._connect() as conn:
            row = conn.execute(
                """
                INSERT INTO runner_registrations (node_id, node_name, agent_version)
                SELECT node_id, %s, %s FROM runner_nodes WHERE node_id = %s
                ON CONFLICT (node_id) DO UPDATE SET node_name = EXCLUDED.node_name,
                    agent_version = EXCLUDED.agent_version
                RETURNING node_id
                """,
                (registration.node_name, registration.agent_version, registration.node_id),
            ).fetchone()
            if row is None:
                raise LeaseError("RUNNER_UNAVAILABLE")
            return RegisteredRunner(runner_id=row["node_id"])

    def reconcile_runner(
        self, runner_id: str, *, after_fencing_token: int = 0, limit: int | None = None
    ) -> tuple[RunnerLease, ...]:
        """Read unclosed leases for the caller's trusted Runner identity."""
        with self._connect() as conn:
            _require_registered(conn, runner_id)
            rows = conn.execute(
                """
                SELECT project_id, run_id, shard_id, attempt, fencing_token, revision,
                       expires_at, stop_requested
                FROM resource_leases
                WHERE node_id = %s AND status = 'active' AND fencing_token > %s
                ORDER BY fencing_token LIMIT %s
                """,
                (runner_id, after_fencing_token, limit),
            )
            return tuple(_runner_lease(row) for row in rows)

    def authorize_runner_telemetry(
        self, runner_id: str, project_id: str, run_id: str, shards: set[tuple[str, int]]
    ) -> None:
        """Match all upload attempts against their original registered Runner."""
        shard_ids, attempts = zip(*shards, strict=True)
        with self._connect() as conn:
            _require_registered(conn, runner_id)
            owned = conn.execute(
                """
                SELECT count(*) AS owned FROM resource_leases l
                JOIN unnest(%s::text[], %s::bigint[]) AS s(shard_id, attempt)
                    ON (l.shard_id, l.attempt) = (s.shard_id, s.attempt)
                WHERE l.node_id = %s AND l.project_id = %s AND l.run_id = %s
                """,
                (list(shard_ids), list(attempts), runner_id, project_id, run_id),
            ).fetchone()
            if owned["owned"] != len(shards):
                raise LeaseError("RUNNER_TELEMETRY_LEASE_MISMATCH")

    def reserve(self, request: ReservationRequest) -> LeaseGrant:
        with self._connect() as conn:
            return self._reserve(conn, request)

    def reserve_execution_plan(
        self,
        request: ReservationRequest,
        actor_member_id: str,
        submission: DatasetExecutionAdmission
        | DatasetExecutionAdmissionRequest
        | SerialDatasetExecutionAdmissionRequest,
    ) -> LeaseGrant:
        project = request.key.project_id
        with self._connect() as conn:
            PostgresProjectMembership.lock_project(conn, project)
            selection = (
                SerialDatasetExecutionAdmissionRequest.model_validate(
                    submission.model_dump(mode="json")
                )
                if isinstance(submission, SerialDatasetExecutionAdmissionRequest)
                else DatasetExecutionAdmissionRequest.model_validate(
                    submission.model_dump(mode="json")
                )
            )
            config = selection.plan.dataset
            if (
                request.dataset is None
                or request.dataset.metadata.ref != config.dataset_ref
                or request.dataset.read_policy != config.read_policy
            ):
                raise LeaseError("EXECUTION_PLAN_INVALID")
            resolved = self._resolve_execution_plan(conn, project, selection)
            if isinstance(resolved, SerialDatasetExecutionAdmission):
                from pts_platform.datasets.native_plan import validate_finite_http_snapshot

                try:
                    for step in resolved.plan.snapshot.payload.steps:
                        validate_finite_http_snapshot(
                            step.snapshot, secret_refs=True, serial_step=True
                        )
                except ValueError:
                    raise LeaseError("EXECUTION_PLAN_INVALID") from None
                columns = {column.name: column.kind for column in request.dataset.metadata.columns}
                steps = resolved.plan.snapshot.payload.steps
                needed = {column for step in steps for column in step.data_variables.values()}
                if (
                    request.dataset.rows > MAX_SERIAL_ROWS
                    or len(resolved.plan.model_dump_json().encode()) > MAX_SERIAL_PLAN_BYTES
                    or not needed.issubset(columns)
                    or any(
                        step.runtime_bearer_parameter in step.data_variables
                        and columns.get(step.data_variables[step.runtime_bearer_parameter])
                        != "string"
                        for step in steps
                    )
                ):
                    raise LeaseError("EXECUTION_PLAN_INVALID")
            auth = resolved.plan.authorization(project, resolved.environment)
            binding_type = (
                SerialExecutionPlanBinding
                if isinstance(resolved, SerialDatasetExecutionAdmission)
                else ExecutionPlanBinding
            )
            binding = binding_type(
                actor_member_id=actor_member_id, plan_sha256=auth.plan_sha256, submission=resolved
            )
            decision = self._execution_decision(conn, project, actor_member_id, auth)
            grant = self._reserve(conn, request, binding) if decision == "authorized" else None
            PostgresProjectMembership.audit_execution(
                conn,
                project,
                actor_member_id,
                auth.environment,
                auth.plan_sha256,
                decision,
                "reservation",
                grant.fencing_token if grant is not None else None,
            )
        if grant is None:
            raise LeaseError(decision.upper())
        return grant

    def _resolve_execution_plan(
        self,
        conn: Connection[DictRow],
        project: str,
        selection: DatasetExecutionAdmissionRequest | SerialDatasetExecutionAdmissionRequest,
    ) -> (
        DatasetExecutionAdmission
        | PublishedDatasetExecutionAdmission
        | SerialDatasetExecutionAdmission
    ):
        plan = selection.plan
        if isinstance(plan, SerialDatasetExecutionSelection):
            reference = plan.scenario
            if reference.project_id != project or plan.dataset.dataset_ref.project_id != project:
                raise LeaseError("PERMISSION_DENIED")
            if "\x00" in project or "\x00" in reference.scenario_id or reference.version >= 10**128:
                raise LeaseError("EXECUTION_PLAN_INVALID")
            scenarios = HttpScenarioDraftVersionStore(
                PostgresVersionRows(
                    self._dsn, VersionTable.HTTP_SCENARIO_DRAFT, read_connection=conn
                ),
                self._http_drafts(conn),
            )
            try:
                snapshot = scenarios.snapshot(
                    project, reference.scenario_id, reference.version, reference.content_sha256
                )
                if snapshot.digest != reference.snapshot_digest:
                    raise LeaseError("EXECUTION_PLAN_INVALID")
                return SerialDatasetExecutionAdmission(
                    environment=selection.environment,
                    plan=SerialDatasetExecutionPlan(
                        schema_version=plan.schema_version, dataset=plan.dataset, snapshot=snapshot
                    ),
                )
            except HttpScenarioDraftVersionError as exc:
                raise LeaseError(str(exc)) from None

        if not isinstance(plan, PublishedDatasetExecutionSelection):
            return DatasetExecutionAdmission(environment=selection.environment, plan=plan)
        reference = plan.publication
        if reference.project_id != project or plan.dataset.dataset_ref.project_id != project:
            raise LeaseError("PERMISSION_DENIED")
        if "\x00" in project or "\x00" in reference.request_id or reference.version >= 10**128:
            raise LeaseError("EXECUTION_PLAN_INVALID")
        try:
            snapshot = self._http_drafts(conn).snapshot_published(
                project, reference.request_id, reference.version, reference.content_sha256
            )
        except HttpDraftVersionError as exc:
            raise LeaseError(str(exc)) from None
        return PublishedDatasetExecutionAdmission(
            environment=selection.environment,
            plan=PublishedDatasetExecutionPlan(
                schema_version=plan.schema_version, dataset=plan.dataset, snapshot=snapshot
            ),
        )

    def _http_drafts(self, conn: Connection[DictRow]) -> HttpDraftVersionStore:
        return HttpDraftVersionStore(
            PostgresVersionRows(self._dsn, VersionTable.HTTP_DRAFT, read_connection=conn),
            PostgresVersionRows(self._dsn, VersionTable.HTTP_PUBLICATION, read_connection=conn),
        )

    def _reserve(
        self,
        conn: Connection[DictRow],
        request: ReservationRequest,
        binding: ExecutionPlanBinding | SerialExecutionPlanBinding | None = None,
    ) -> LeaseGrant:
        key = request.key
        if request.dataset and request.dataset.metadata.ref.project_id != key.project_id:
            raise LeaseError("PERMISSION_DENIED")
        PostgresProjectMembership.lock_project(conn, key.project_id)
        for_execution = request.dataset is not None and request.dataset.read_policy is not None
        content = request.model_dump_json()
        if binding is not None:
            content = "\n".join(
                (
                    content,
                    binding.actor_member_id,
                    binding.submission.environment,
                    binding.plan_sha256,
                )
            )
        digest = sha256(content.encode()).hexdigest()
        shard = _shard(key)
        _register_run(conn, key, request.chain_id)
        conn.execute("INSERT INTO lease_shards VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", shard)
        conn.execute(_LOCK_SHARD, shard)
        existing = _lookup(conn, key, lock=for_execution)
        if existing is not None:
            if existing["request_digest"] != digest:
                raise LeaseError("RESERVATION_CONFLICT")
            if for_execution:
                now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
                if existing["status"] != "active" or existing["expires_at"] <= now:
                    raise LeaseError("LEASE_EXPIRED")
            if binding is not None and isinstance(
                binding.submission,
                (PublishedDatasetExecutionAdmission, SerialDatasetExecutionAdmission),
            ):
                stored = conn.execute(
                    """
                    SELECT actor_member_id, environment, plan_sha256, plan
                    FROM dataset_execution_plans WHERE fencing_token = %s
                    """,
                    (existing["fencing_token"],),
                ).fetchone()
                if (
                    stored is None
                    or stored["actor_member_id"] != binding.actor_member_id
                    or stored["environment"] != binding.submission.environment
                    or stored["plan_sha256"] != binding.plan_sha256
                    or checksum(stored["plan"]) != binding.plan_sha256
                ):
                    raise LeaseError("EXECUTION_PLAN_INVALID")
            return _grant(conn, existing)
        serial = binding is not None and isinstance(
            binding.submission, SerialDatasetExecutionAdmission
        )
        if (
            conn.execute(
                """
            SELECT 1 FROM resource_leases l
            LEFT JOIN dataset_execution_plans p ON p.fencing_token = l.fencing_token
            WHERE l.project_id = %s AND l.run_id = %s
              AND (coalesce(p.plan ->> 'kind', '') = 'serial') <> %s
            LIMIT 1
            """,
                (key.project_id, key.run_id, serial),
            ).fetchone()
            is not None
        ):
            raise LeaseError("RESERVATION_CONFLICT")
        latest = conn.execute(_LATEST, shard).fetchone()
        if latest is not None:
            if key.attempt <= latest["attempt"]:
                raise LeaseError("STALE_ATTEMPT")
            if latest["status"] == "active":
                raise LeaseError("SHARD_BUSY")

        host_id = _reserve_capacity(conn, request)
        allocation = _allocate_rows(conn, key, request.dataset) if request.dataset else None
        accounts = (
            _claim_accounts(conn, key.project_id, request.accounts) if request.accounts else ()
        )
        row = conn.execute(
            """
            INSERT INTO resource_leases (
                project_id, run_id, shard_id, attempt, request_digest, host_id, node_id,
                cpu_millicores, memory_bytes, file_descriptors, connections, bandwidth_mbps,
                ttl_seconds, expires_at
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                clock_timestamp() + make_interval(secs => %s)
            ) RETURNING *
            """,
            (
                *shard,
                key.attempt,
                digest,
                host_id,
                request.node_id,
                request.resources.cpu_millicores,
                request.resources.memory_bytes,
                request.resources.file_descriptors,
                request.resources.connections,
                request.resources.bandwidth_mbps,
                request.ttl_seconds,
                request.ttl_seconds,
            ),
        ).fetchone()
        fence = row["fencing_token"]
        if allocation is not None:
            ref = allocation.dataset_ref
            conn.execute(
                """
                INSERT INTO dataset_allocations (
                    fencing_token, project_id, dataset_id, version, content_sha256,
                    schema_sha256, row_count, start_row, end_row
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    fence,
                    ref.project_id,
                    ref.dataset_id,
                    ref.version,
                    ref.content_sha256,
                    ref.schema_sha256,
                    request.dataset.metadata.row_count,
                    allocation.start_row,
                    allocation.end_row,
                ),
            )
            if request.dataset.read_policy is not None:
                conn.execute(
                    "UPDATE dataset_allocations SET read_policy = %s WHERE fencing_token = %s",
                    (Jsonb(request.dataset.read_policy.model_dump(mode="json")), fence),
                )
        if accounts:
            with conn.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO account_leases (fencing_token, project_id, account_id) "
                    "VALUES (%s, %s, %s)",
                    [(fence, key.project_id, account) for account in accounts],
                )
        if binding is not None:
            submission = binding.submission
            conn.execute(
                """
                INSERT INTO dataset_execution_plans
                    (fencing_token, actor_member_id, environment, plan_sha256, plan)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (
                    fence,
                    binding.actor_member_id,
                    submission.environment,
                    binding.plan_sha256,
                    Jsonb(submission.plan.model_dump(mode="json")),
                ),
            )
        _event(conn, fence, "formal_reserved" if binding is not None else "reserved")
        return _grant(conn, row)

    def renew(self, key: LeaseKey, fence: int, *, revision: int, ttl_seconds: int) -> LeaseGrant:
        renewal = Renewal(revision=revision, ttl_seconds=ttl_seconds)
        with self._connect() as conn:
            row = _owned(conn, key, fence)
            now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
            if row["status"] != "active" or row["expires_at"] <= now:
                raise LeaseError("LEASE_EXPIRED")
            if row["stop_requested"]:
                raise LeaseError("SCOPE_STOPPED")
            if renewal.revision == row["revision"] and renewal.ttl_seconds == row["ttl_seconds"]:
                return _grant(conn, row)
            if renewal.revision != row["revision"] + 1:
                raise LeaseError("REVISION_CONFLICT")
            expires_at = max(row["expires_at"], now + timedelta(seconds=renewal.ttl_seconds))
            updated = conn.execute(
                """
                UPDATE resource_leases SET revision = %s, expires_at = %s, ttl_seconds = %s
                WHERE fencing_token = %s RETURNING *
                """,
                (renewal.revision, expires_at, renewal.ttl_seconds, fence),
            ).fetchone()
            return _grant(conn, updated)

    def confirm_stopped(self, key: LeaseKey, fence: int) -> LeaseGrant:
        """Release capacity after the trusted caller has verified traffic stopped."""
        return self._close(key, fence, stopped=True)

    def confirm_runner_stopped(
        self,
        runner_id: str,
        key: LeaseKey,
        fence: int,
        *,
        exhaustion: DatasetExhaustion | None = None,
    ) -> LeaseGrant:
        """Apply confirmed local termination from the caller's trusted Runner identity."""
        if not isinstance(runner_id, str) or not runner_id:
            raise LeaseError("RUNNER_NOT_REGISTERED")
        if exhaustion is None:
            return self._close(key, fence, stopped=True, runner_id=runner_id)
        with self._connect() as conn:
            _require_registered(conn, runner_id)
            # Reserve and completion take scope locks before lease locks.
            chain_id = _lock_completion_scope(conn, key)
            row = _owned(conn, key, fence)
            if row["node_id"] != runner_id:
                raise LeaseError("RUNNER_LEASE_MISMATCH")
            dataset = conn.execute(
                "SELECT read_policy ->> 'exhaustion' AS action FROM dataset_allocations "
                "WHERE fencing_token = %s",
                (fence,),
            ).fetchone()
            if exhaustion not in ("stop_run", "stop_chain") or (
                dataset is None or dataset["action"] != exhaustion
            ):
                raise LeaseError("DATASET_EXHAUSTION_MISMATCH")
            if row["status"] != "active" or row["stop_requested"]:
                return _finish_lease(conn, row, stopped=True)
            grant = _finish_lease(conn, row, stopped=True, exhaustion=exhaustion)
            _request_scope_stop(conn, key, chain_id, exhaustion)
            return grant

    def reap_expired(self, key: LeaseKey, fence: int) -> LeaseGrant:
        """Release capacity after the Runner's TTL and the buffer elapsed."""
        return self._close(key, fence, stopped=False)

    def reap_next_dataset_lease(self) -> bool:
        """Reclaim one expired P04 lease or lease evicted by its execution scope."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT l.* FROM resource_leases l
                LEFT JOIN dataset_allocations d USING (fencing_token)
                WHERE l.status = 'active' AND l.expires_at <= statement_timestamp() - %s
                  AND (l.stop_requested OR d.read_policy IS NOT NULL)
                ORDER BY l.expires_at, l.fencing_token
                LIMIT 1 FOR UPDATE OF l SKIP LOCKED
                """,
                (RECLAIM_BUFFER,),
            ).fetchone()
            if row is None:
                return False
            _finish_lease(conn, row, stopped=False)
            return True

    def _close(
        self, key: LeaseKey, fence: int, *, stopped: bool, runner_id: str | None = None
    ) -> LeaseGrant:
        with self._connect() as conn:
            if runner_id is not None:
                _require_registered(conn, runner_id)
            row = _owned(conn, key, fence)
            if runner_id is not None and row["node_id"] != runner_id:
                raise LeaseError("RUNNER_LEASE_MISMATCH")
            return _finish_lease(conn, row, stopped=stopped)

    def confirm_accounts_clean(self, key: LeaseKey, fence: int) -> None:
        """Unquarantine accounts only after reconciling all of this attempt's accounts."""
        with self._connect() as conn:
            row = _owned(conn, key, fence)
            if row["status"] == "active":
                raise LeaseError("LEASE_ACTIVE")
            conn.execute(
                """
                UPDATE account_leases SET status = 'released'
                WHERE fencing_token = %s AND status = 'quarantined'
                """,
                (fence,),
            )
