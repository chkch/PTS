"""Atomic ledger operations for a trusted scheduler and reconciler."""

from collections.abc import Callable
from datetime import timedelta
from hashlib import sha256
from typing import Literal

import psycopg
from psycopg import Connection, IsolationLevel
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from pts_platform.datasets.allocation import DatasetExhausted, plan_unique
from pts_platform.datasets.models import Allocation, DatasetRef, ReadPolicy, ShardDemand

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

RECLAIM_BUFFER = timedelta(seconds=5)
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
        **lease.model_dump(),
        node_id=row["node_id"],
        status=row["status"],
        allocation=_allocation(lease.key, interval) if interval is not None else None,
        account_ids=account_ids,
    )


def _runner_command(row: DictRow) -> RunnerCommand:
    lease = _runner_lease(row)
    return RunnerCommand(
        command_id=row["event_id"],
        event_type=row["event_type"],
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


def _stage_runner_command(conn: Connection[DictRow], event: OutboxEvent) -> None:
    if event.event_type != "reserved":
        conn.execute(
            """
            UPDATE runner_commands AS command SET superseded = true
            FROM outbox_events AS earlier
            WHERE command.event_id = earlier.event_id AND command.acknowledged_at IS NULL
              AND earlier.fencing_token = %s AND (
                  earlier.event_type = 'reserved'
                  OR (%s AND earlier.event_type = 'stop_requested')
              )
            """,
            (event.lease.fencing_token, event.event_type == "closed"),
        )
    conn.execute(
        """
        INSERT INTO runner_commands (event_id, node_id) VALUES (%s, %s)
        ON CONFLICT (event_id) DO NOTHING
        """,
        (event.event_id, event.lease.node_id),
    )


class PostgresLeaseStore:
    """Each call owns its transaction. Use only with trusted control-plane inputs."""

    def __init__(self, dsn: str):
        self._dsn = dsn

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
        with self._connect() as conn:
            pending = conn.execute(
                """
                SELECT event_id, fencing_token, event_type FROM outbox_events
                WHERE completed_at IS NULL AND available_at <= statement_timestamp()
                ORDER BY available_at, event_id LIMIT 1 FOR UPDATE SKIP LOCKED
                """
            ).fetchone()
            if pending is None:
                return "empty"

            event_id = pending["event_id"]
            row = conn.execute(
                "SELECT * FROM resource_leases WHERE fencing_token = %s FOR UPDATE",
                (pending["fencing_token"],),
            ).fetchone()
            event = OutboxEvent(
                event_id=event_id, event_type=pending["event_type"], lease=_grant(conn, row)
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
        return self.deliver_next_event(_stage_runner_command)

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
            _require_registered(conn, runner_id)
            rows = conn.execute(
                """
                SELECT e.event_id, e.event_type, l.project_id, l.run_id, l.shard_id,
                       l.attempt, l.fencing_token, l.revision, l.expires_at,
                       d.dataset_id, d.version, d.content_sha256, d.schema_sha256,
                       d.start_row, d.end_row, d.read_policy
                FROM runner_commands c
                JOIN outbox_events e ON e.event_id = c.event_id
                JOIN resource_leases l
                    ON l.fencing_token = e.fencing_token AND l.node_id = c.node_id
                LEFT JOIN dataset_allocations d
                    ON d.fencing_token = l.fencing_token AND e.event_type = 'reserved'
                    AND d.read_policy IS NOT NULL
                WHERE c.node_id = %s AND c.acknowledged_at IS NULL AND NOT c.superseded
                  AND (%s OR d.read_policy IS NULL)
                  AND (
                    e.event_type = 'closed'
                    OR (e.event_type = 'stop_requested' AND %s AND l.status = 'active')
                    OR (e.event_type = 'reserved' AND l.status = 'active'
                        AND NOT l.stop_requested AND l.expires_at > statement_timestamp())
                  )
                ORDER BY c.event_id LIMIT %s
                """,
                (runner_id, include_dataset_commands, include_stop_requests, limit),
            )
            return tuple(_runner_command(row) for row in rows)

    def ack_runner_command(self, runner_id: str, command_id: int) -> None:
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
                WHERE c.event_id = %s AND c.node_id = %s AND e.event_type = 'reserved'
                FOR UPDATE OF l
                """,
                (command_id, runner_id),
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
                WHERE event_id = %s AND node_id = %s
                  AND (%s OR acknowledged_at IS NOT NULL
                       OR (NOT superseded AND %s > clock_timestamp()))
                RETURNING event_id
                """,
                (command_id, runner_id, dataset_lease is None or lease_stopping, active_deadline),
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
                SELECT project_id, run_id, shard_id, attempt, fencing_token, revision, expires_at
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
        key = request.key
        if request.dataset and request.dataset.metadata.ref.project_id != key.project_id:
            raise LeaseError("PERMISSION_DENIED")
        for_execution = request.dataset is not None and request.dataset.read_policy is not None
        digest = sha256(request.model_dump_json().encode()).hexdigest()
        shard = _shard(key)
        with self._connect() as conn:
            _register_run(conn, key, request.chain_id)
            conn.execute(
                "INSERT INTO lease_shards VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", shard
            )
            conn.execute(_LOCK_SHARD, shard)
            existing = _lookup(conn, key, lock=for_execution)
            if existing is not None:
                if existing["request_digest"] != digest:
                    raise LeaseError("RESERVATION_CONFLICT")
                if for_execution:
                    now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
                    if existing["status"] != "active" or existing["expires_at"] <= now:
                        raise LeaseError("LEASE_EXPIRED")
                return _grant(conn, existing)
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
            _event(conn, fence, "reserved")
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
