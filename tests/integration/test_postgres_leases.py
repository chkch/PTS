"""Real PostgreSQL contracts. Set PTS_TEST_POSTGRES_DSN to enable."""

import os
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from threading import Barrier, Event
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pts_platform.datasets.models import (
    Column,
    DatasetDefinition,
    DatasetMetadata,
    DatasetRef,
    ReadPolicy,
    schema_digest,
)
from pts_platform.datasets.storage import PostgresDatasetVersionStore
from pts_platform.leases import (
    AccountDemand,
    DatasetDemand,
    LeaseError,
    LeaseKey,
    PostgresLeaseStore,
    ReservationRequest,
    Resources,
    RunnerRegistration,
)

ROOT = Path(__file__).resolve().parents[2]
COLUMNS = (Column(name="account"),)
REF = DatasetRef(
    project_id="p",
    dataset_id="d",
    version=1,
    content_sha256="a" * 64,
    schema_sha256=schema_digest("csv", COLUMNS),
)
METADATA = DatasetMetadata(ref=REF, format="csv", size_bytes=100, row_count=10, columns=COLUMNS)


@pytest.fixture
def db(monkeypatch, request):
    base = os.getenv("PTS_TEST_POSTGRES_DSN")
    if not base:
        pytest.skip("PTS_TEST_POSTGRES_DSN is required for real PostgreSQL integration")
    schema = f"leases_{uuid4().hex}"
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        dsn = make_conninfo(base, options=f"-c search_path={schema} -c statement_timeout=10000")
        monkeypatch.setenv("PTS_POSTGRES_DSN", dsn)
        config = Config(ROOT / "alembic.ini")
        try:
            command.upgrade(config, getattr(request, "param", "head"))
            with psycopg.connect(dsn) as conn:
                conn.execute(
                    "INSERT INTO resource_host_budgets VALUES "
                    "('h1', 10, 10, 10, 10, 10, 2), ('h2', 10, 10, 10, 10, 10, 2)"
                )
                conn.execute(
                    "INSERT INTO runner_nodes VALUES "
                    "('n1', 'h1', 8, 8, 8, 8, 8, 2), ('n2', 'h1', 8, 8, 8, 8, 8, 2), "
                    "('n3', 'h2', 8, 8, 8, 8, 8, 2)"
                )
                conn.execute(
                    """INSERT INTO dataset_versions
                       (project_id, dataset_id, version, content_sha256, schema_sha256, row_count)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                    ("p", "d", 1, REF.content_sha256, REF.schema_sha256, 10),
                )
                conn.execute("INSERT INTO account_pools VALUES ('p', 'pool'), ('other', 'pool')")
                conn.execute(
                    "INSERT INTO test_accounts VALUES "
                    "('p', 'a1', 'pool', 'test-ref-1'), ('p', 'a2', 'pool', 'test-ref-2'), "
                    "('other', 'a1', 'pool', 'test-ref-3')"
                )
            yield dsn
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def request(
    shard="s1",
    *,
    run="r",
    project="p",
    attempt=1,
    node="n1",
    cpu=1,
    rows=0,
    accounts=0,
    read_policy=None,
    chain_id=None,
):
    return ReservationRequest(
        key=LeaseKey(project_id=project, run_id=run, shard_id=shard, attempt=attempt),
        node_id=node,
        chain_id=chain_id,
        resources=Resources(cpu_millicores=cpu, memory_bytes=1),
        ttl_seconds=15,
        dataset=DatasetDemand(metadata=METADATA, rows=rows, read_policy=read_policy)
        if rows
        else None,
        accounts=AccountDemand(pool_id="pool", count=accounts) if accounts else None,
    )


def legacy_reservation(db, reservation, *, closed=False):
    """Seed pre-0007 records without running the current scheduler on an old schema."""
    key = reservation.key
    scope = (key.project_id, key.run_id, key.shard_id)
    with psycopg.connect(db) as conn:
        conn.execute("INSERT INTO lease_shards VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", scope)
        (fence,) = conn.execute(
            """
            INSERT INTO resource_leases (
                project_id, run_id, shard_id, attempt, request_digest, host_id, node_id,
                cpu_millicores, memory_bytes, file_descriptors, connections, bandwidth_mbps,
                ttl_seconds, expires_at
            )
            SELECT %s, %s, %s, %s, %s, host_id, node_id, 1, 1, 0, 0, 0, 15,
                   clock_timestamp() + interval '15 seconds'
            FROM runner_nodes WHERE node_id = %s RETURNING fencing_token
            """,
            (
                *scope,
                key.attempt,
                sha256(reservation.model_dump_json().encode()).hexdigest(),
                reservation.node_id,
            ),
        ).fetchone()
        conn.execute(
            "INSERT INTO outbox_events (fencing_token, event_type) VALUES (%s, 'reserved')",
            (fence,),
        )
        if closed:
            conn.execute(
                "UPDATE resource_leases SET status = 'stopped', closed_at = clock_timestamp() "
                "WHERE fencing_token = %s",
                (fence,),
            )
            conn.execute(
                "INSERT INTO outbox_events (fencing_token, event_type) VALUES (%s, 'closed')",
                (fence,),
            )
    return PostgresLeaseStore(db).get(key)


def race(dsn, *requests):
    barrier = Barrier(len(requests))

    def reserve(item):
        barrier.wait(timeout=10)
        try:
            return PostgresLeaseStore(dsn).reserve(item)
        except LeaseError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=len(requests)) as pool:
        return list(pool.map(reserve, requests))


def query(dsn, statement, params=None):
    with psycopg.connect(dsn) as conn:
        return conn.execute(statement, params).fetchall()


def test_shared_host_serializes_budget_across_nodes(db):
    results = race(db, request(cpu=6), request("s2", node="n2", cpu=6))
    assert results.count("INSUFFICIENT_RESOURCES") == 1
    assert query(db, "SELECT sum(cpu_millicores) FROM resource_leases") == [(6,)]


def test_legacy_dataset_reservation_digest_still_replays(db):
    store = PostgresLeaseStore(db)
    demand = request(rows=2)
    lease = store.reserve(demand)
    # Digest produced by the reservation contract before scheduler read policies.
    old_digest = "75d01553d8048613aa763dfe1a1056369461844fb9a5a9e993bb723ea1d18822"
    assert query(db, "SELECT request_digest FROM resource_leases") == [(old_digest,)]
    assert store.reserve(demand) == lease
    assert query(db, "SELECT next_row FROM dataset_versions") == [(2,)]


@pytest.mark.parametrize(
    "field", ["memory_bytes", "file_descriptors", "connections", "bandwidth_mbps"]
)
def test_each_node_and_host_dimension_is_enforced(db, field):
    store = PostgresLeaseStore(db)
    first = request()
    large = first.resources.model_copy(update={field: 6})
    store.reserve(first.model_copy(update={"resources": large}))
    for node in ("n1", "n2"):
        second = request("s2", node=node)
        with pytest.raises(LeaseError, match="INSUFFICIENT_RESOURCES"):
            store.reserve(second.model_copy(update={"resources": large}))


def test_active_runs_are_distinct_and_project_scoped(db):
    store = PostgresLeaseStore(db)
    store.reserve(request())
    store.reserve(request("s2", node="n2"))
    store.reserve(request(project="other"))
    with pytest.raises(LeaseError, match="INSUFFICIENT_RESOURCES"):
        store.reserve(request(run="r2", node="n2"))


def test_atomic_rollback_leaves_no_lease_cursor_or_event(db):
    store = PostgresLeaseStore(db)
    with pytest.raises(LeaseError, match="ACCOUNTS_UNAVAILABLE"):
        store.reserve(request(rows=4, accounts=3))
    with pytest.raises(LeaseError, match="DATASET_EXHAUSTED"):
        store.reserve(request(rows=11, accounts=1))
    assert query(db, "SELECT next_row FROM dataset_versions") == [(0,)]
    for table in (
        "lease_shards",
        "resource_leases",
        "dataset_allocations",
        "account_leases",
        "outbox_events",
    ):
        assert query(db, sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))) == [(0,)]
    good = store.reserve(request(rows=4, accounts=2))
    assert (good.allocation.start_row, good.allocation.end_row) == (0, 4)
    assert good.account_ids == ("a1", "a2")


def test_late_outbox_error_rolls_back_all_reservations(db):
    with psycopg.connect(db) as conn:
        conn.execute("ALTER TABLE outbox_events ADD CHECK (event_type <> 'reserved')")
    store = PostgresLeaseStore(db)
    with pytest.raises(psycopg.errors.CheckViolation):
        store.reserve(request(rows=3, accounts=1))
    assert query(db, "SELECT next_row FROM dataset_versions") == [(0,)]
    for table in ("resource_leases", "dataset_allocations", "account_leases"):
        assert query(db, sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))) == [(0,)]


def test_dataset_is_scoped_and_pinned_by_both_digests(db):
    store = PostgresLeaseStore(db)
    with pytest.raises(LeaseError, match="PERMISSION_DENIED"):
        store.reserve(request(project="other", rows=1))
    original = request(rows=1)
    variants = (
        METADATA.model_copy(update={"ref": REF.model_copy(update={"content_sha256": "b" * 64})}),
        DatasetMetadata(
            ref=REF.model_copy(update={"schema_sha256": schema_digest("csv", (Column(name="x"),))}),
            format="csv",
            size_bytes=100,
            row_count=10,
            columns=(Column(name="x"),),
        ),
        METADATA.model_copy(update={"row_count": METADATA.row_count + 1}),
    )
    for metadata in variants:
        modified = original.model_copy(update={"dataset": DatasetDemand(metadata=metadata, rows=1)})
        with pytest.raises(LeaseError, match="DATASET_VERSION_MISMATCH"):
            store.reserve(modified)
    assert store.reserve(original).allocation.dataset_ref == REF
    with pytest.raises(psycopg.errors.ForeignKeyViolation), psycopg.connect(db) as conn:
        conn.execute("UPDATE dataset_versions SET content_sha256 = %s", ("b" * 64,))


def test_concurrent_ranges_and_exact_replay_survive_new_connection(db):
    first = request(rows=3, accounts=1)
    second = request("s2", node="n3", rows=4)
    grants = race(db, first, first, second)
    assert grants[0] == grants[1] == PostgresLeaseStore(db).get(first.key)
    ranges = sorted((g.allocation.start_row, g.allocation.end_row) for g in (grants[0], grants[2]))
    assert ranges[0][0] == 0
    assert ranges[0][1] == ranges[1][0]
    assert ranges[1][1] == 7
    assert query(db, "SELECT count(*) FROM outbox_events") == [(2,)]
    with pytest.raises(LeaseError, match="RESERVATION_CONFLICT"):
        PostgresLeaseStore(db).reserve(request(rows=2, accounts=1))


def test_simultaneous_account_claims_are_exclusive_across_hosts(db):
    results = race(db, request(accounts=2), request("s2", node="n3", accounts=2))
    assert results.count("ACCOUNTS_UNAVAILABLE") == 1
    grant = next(item for item in results if not isinstance(item, str))
    assert grant.account_ids == ("a1", "a2")


def test_close_quarantines_accounts_and_fences_previous_attempt(db):
    store = PostgresLeaseStore(db)
    first = request(rows=3, accounts=2)
    old = store.reserve(first)
    with pytest.raises(LeaseError, match="SHARD_BUSY"):
        store.reserve(request(attempt=2))
    with pytest.raises(LeaseError, match="LEASE_ACTIVE"):
        store.confirm_accounts_clean(first.key, old.fencing_token)
    assert store.confirm_stopped(first.key, old.fencing_token).status == "stopped"
    assert store.reserve(first).status == "stopped"
    with pytest.raises(LeaseError, match="ACCOUNTS_UNAVAILABLE"):
        store.reserve(request(attempt=2, accounts=2))
    store.confirm_accounts_clean(first.key, old.fencing_token)
    new = store.reserve(request(attempt=2, rows=2, accounts=2))
    assert new.fencing_token > old.fencing_token
    assert new.allocation.start_row == 3
    assert new.account_ids == old.account_ids
    store.confirm_accounts_clean(first.key, old.fencing_token)
    store.confirm_stopped(first.key, old.fencing_token)
    with pytest.raises(LeaseError, match="ACCOUNTS_UNAVAILABLE"):
        store.reserve(request("s2", accounts=1))
    with pytest.raises(LeaseError, match="STALE_FENCE"):
        store.confirm_stopped(new.key, old.fencing_token)
    store.reserve(request(attempt=2, shard="skipped"))
    with pytest.raises(LeaseError, match="STALE_ATTEMPT"):
        store.reserve(request(attempt=1, shard="skipped"))
    assert query(
        db,
        "SELECT event_type FROM outbox_events WHERE fencing_token = %s ORDER BY event_type",
        (old.fencing_token,),
    ) == [("closed",), ("reserved",)]


def test_renewal_uses_revision_and_expiry_is_conservative(db):
    store = PostgresLeaseStore(db)
    active = store.reserve(request(cpu=8, accounts=1))
    key, fence = active.key, active.fencing_token
    extended = store.renew(key, fence, revision=1, ttl_seconds=40)
    assert extended.expires_at > active.expires_at
    assert store.renew(key, fence, revision=1, ttl_seconds=40) == extended
    assert store.renew(key, fence, revision=2, ttl_seconds=1).expires_at == extended.expires_at
    with pytest.raises(LeaseError, match="REVISION_CONFLICT"):
        store.renew(key, fence, revision=1, ttl_seconds=41)
    with pytest.raises(LeaseError, match="REVISION_CONFLICT"):
        store.renew(key, fence, revision=4, ttl_seconds=40)
    with psycopg.connect(db) as conn:
        conn.execute(
            "UPDATE resource_leases SET expires_at = clock_timestamp() - interval '1 second'"
        )
    with pytest.raises(LeaseError, match="LEASE_EXPIRED"):
        store.renew(key, fence, revision=3, ttl_seconds=40)
    with pytest.raises(LeaseError, match="LEASE_NOT_RECLAIMABLE"):
        store.reap_expired(key, fence)
    with pytest.raises(LeaseError, match="INSUFFICIENT_RESOURCES"):
        store.reserve(request("s2", node="n2", cpu=3))
    with psycopg.connect(db) as conn:
        conn.execute(
            "UPDATE resource_leases SET expires_at = clock_timestamp() - interval '6 seconds'"
        )
    assert store.reap_expired(key, fence).status == "expired"
    assert store.reap_expired(key, fence).status == "expired"
    store.reserve(request("s2", node="n2", cpu=3, accounts=1))
    assert query(db, "SELECT status FROM account_leases ORDER BY fencing_token") == [
        ("quarantined",),
        ("held",),
    ]


def test_close_failure_preserves_capacity_and_account_ownership(db):
    store = PostgresLeaseStore(db)
    grant = store.reserve(request(cpu=8, accounts=2))
    with psycopg.connect(db) as conn:
        conn.execute("ALTER TABLE outbox_events ADD CHECK (event_type <> 'closed')")
    with pytest.raises(psycopg.errors.CheckViolation):
        store.confirm_stopped(grant.key, grant.fencing_token)
    assert store.get(grant.key) == grant
    assert query(db, "SELECT DISTINCT status FROM account_leases") == [("held",)]
    with pytest.raises(LeaseError, match="INSUFFICIENT_RESOURCES"):
        store.reserve(request("s2", node="n2", cpu=3))


def test_parallel_first_attempts_on_different_hosts_cannot_both_own_shard(db):
    results = race(db, request(node="n1"), request(node="n3"))
    assert results.count("RESERVATION_CONFLICT") == 1
    assert query(db, "SELECT count(*) FROM resource_leases") == [(1,)]


def test_migration_upgrade_replay_preserves_durable_data(db):
    store = PostgresLeaseStore(db)
    grant = store.reserve(request(rows=2, accounts=1))
    command.upgrade(Config(ROOT / "alembic.ini"), "head")
    assert PostgresLeaseStore(db).get(grant.key) == grant


def test_runner_registration_is_persistent_and_bound_to_provisioned_nodes(db):
    registration = RunnerRegistration(node_id="n1", node_name="runner-one", agent_version="1")
    store = PostgresLeaseStore(db)
    first = store.register_runner(registration)
    assert first.runner_id == "n1"
    assert (first.heartbeat_interval_seconds, first.lease_ttl_seconds) == (5, 15)
    restarted = PostgresLeaseStore(db)
    assert restarted.register_runner(registration) == first
    updated = RunnerRegistration(node_id="n1", node_name="renamed", agent_version="2")
    assert restarted.register_runner(updated) == first
    assert query(db, "SELECT node_id, node_name, agent_version FROM runner_registrations") == [
        ("n1", "renamed", "2")
    ]
    with pytest.raises(LeaseError, match="RUNNER_UNAVAILABLE"):
        store.register_runner(
            RunnerRegistration(node_id="unknown", node_name="unknown", agent_version="1")
        )


def register_runner(store, node="n1"):
    return store.register_runner(
        RunnerRegistration(node_id=node, node_name=node, agent_version="1")
    ).runner_id


@pytest.mark.parametrize("db", ["0001_postgres_leases"], indirect=True)
def test_runner_reconcile_after_control_plane_restart_lists_only_owned_unclosed_leases(db):
    store = PostgresLeaseStore(db)
    owned = legacy_reservation(db, request())
    other = legacy_reservation(db, request("s2", node="n2"))
    legacy_reservation(db, request("s3"), closed=True)
    command.upgrade(Config(ROOT / "alembic.ini"), "head")
    with pytest.raises(LeaseError, match="RUNNER_NOT_REGISTERED"):
        store.reconcile_runner("n1")

    register_runner(store)
    register_runner(store, "n2")
    store.renew(owned.key, owned.fencing_token, revision=1, ttl_seconds=20)
    query(
        db,
        "UPDATE resource_leases SET expires_at = clock_timestamp() - interval '10 seconds' "
        "WHERE fencing_token = %s RETURNING fencing_token",
        (owned.fencing_token,),
    )
    restarted = PostgresLeaseStore(db)
    current = restarted.get(owned.key)
    (pending,) = restarted.reconcile_runner("n1")
    assert pending.model_dump() == {
        "key": current.key.model_dump(),
        "fencing_token": current.fencing_token,
        "revision": 1,
        "expires_at": current.expires_at,
    }
    assert restarted.reconcile_runner("n2")[0].key == other.key
    assert restarted.get(owned.key).status == "active"
    with pytest.raises(LeaseError, match="SHARD_BUSY"):
        restarted.reserve(request(attempt=2))


def test_runner_stop_confirmation_is_owned_and_idempotent_across_attempts(db):
    store = PostgresLeaseStore(db)
    first = store.reserve(request(accounts=1))

    with pytest.raises(LeaseError, match="RUNNER_NOT_REGISTERED"):
        store.confirm_runner_stopped("n1", first.key, first.fencing_token)
    with pytest.raises(LeaseError, match="RUNNER_NOT_REGISTERED"):
        store.confirm_runner_stopped(None, first.key, first.fencing_token)
    register_runner(store)
    register_runner(store, "n2")
    with pytest.raises(LeaseError, match="RUNNER_LEASE_MISMATCH"):
        store.confirm_runner_stopped("n2", first.key, first.fencing_token)
    assert store.get(first.key) == first

    barrier = Barrier(2)

    def confirm(_):
        barrier.wait(timeout=10)
        return PostgresLeaseStore(db).confirm_runner_stopped("n1", first.key, first.fencing_token)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert [grant.status for grant in pool.map(confirm, range(2))] == ["stopped", "stopped"]
    assert query(db, "SELECT status FROM account_leases") == [("quarantined",)]

    second = store.reserve(request(attempt=2, node="n2"))
    with pytest.raises(LeaseError, match="STALE_FENCE"):
        store.confirm_runner_stopped("n2", second.key, first.fencing_token)
    assert store.confirm_runner_stopped("n1", first.key, first.fencing_token).status == "stopped"
    assert store.get(second.key) == second
    assert query(db, "SELECT fencing_token FROM outbox_events WHERE event_type = 'closed'") == [
        (first.fencing_token,)
    ]


@pytest.mark.parametrize("db", ["0002_runner_registration"], indirect=True)
def test_outbox_delivers_events_from_existing_ledger(db):
    store = PostgresLeaseStore(db)
    lease = legacy_reservation(db, request())
    config = Config(ROOT / "alembic.ini")
    command.upgrade(config, "head")
    seen = []

    assert store.deliver_next_event(lambda conn, event: seen.append(event)) == "delivered"
    assert [(event.event_type, event.lease) for event in seen] == [("reserved", lease)]
    assert PostgresLeaseStore(db).deliver_next_event(pytest.fail) == "empty"


def test_outbox_concurrent_consumers_skip_locked_and_do_not_redeliver(db):
    store = PostgresLeaseStore(db)
    first = store.reserve(request())
    second = store.reserve(request("s2"))
    entered, release = Event(), Event()
    seen = []

    def held(conn, event):
        seen.append(event.lease.fencing_token)
        entered.set()
        assert release.wait(timeout=5)

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(store.deliver_next_event, held)
        try:
            assert entered.wait(timeout=5)
            assert (
                store.deliver_next_event(lambda conn, event: seen.append(event.lease.fencing_token))
                == "delivered"
            )
            assert store.deliver_next_event(pytest.fail) == "empty"
        finally:
            release.set()

    assert pending.result() == "delivered"
    assert seen == [first.fencing_token, second.fencing_token]
    assert PostgresLeaseStore(db).deliver_next_event(pytest.fail) == "empty"


@pytest.mark.parametrize("error_type", [RuntimeError, psycopg.errors.DivisionByZero])
def test_outbox_rolls_back_consumer_and_retries_same_event_after_delay(db, error_type):
    store = PostgresLeaseStore(db)
    store.reserve(request())
    store.reserve(request("s2"))
    with psycopg.connect(db) as conn:
        conn.execute("CREATE TABLE consumed (id bigint PRIMARY KEY)")
    seen = []

    def record(conn, event):
        seen.append(event.event_id)
        conn.execute("INSERT INTO consumed VALUES (%s)", (event.event_id,))

    def fail_after_write(conn, event):
        record(conn, event)
        if error_type is RuntimeError:
            raise RuntimeError("consumer failed")
        conn.execute("SELECT 1 / 0")

    with pytest.raises(error_type):
        store.deliver_next_event(fail_after_write)
    assert query(db, "SELECT * FROM consumed") == []
    assert store.deliver_next_event(record) == "delivered"
    assert store.deliver_next_event(pytest.fail) == "empty"
    with psycopg.connect(db) as conn:
        conn.execute(
            "UPDATE outbox_events SET available_at = clock_timestamp() WHERE event_id = %s",
            (seen[0],),
        )
    assert PostgresLeaseStore(db).deliver_next_event(record) == "delivered"
    assert seen[0] == seen[2] != seen[1]
    assert query(db, "SELECT id FROM consumed ORDER BY id") == [(seen[0],), (seen[1],)]
    assert store.deliver_next_event(pytest.fail) == "empty"


def test_outbox_completion_error_rolls_back_consumer_writes(db):
    store = PostgresLeaseStore(db)
    store.reserve(request())
    with psycopg.connect(db) as conn:
        conn.execute("CREATE TABLE consumed (id bigint PRIMARY KEY)")
        conn.execute(
            "ALTER TABLE outbox_events ADD CONSTRAINT block_completion CHECK (completed_at IS NULL)"
        )

    def record(conn, event):
        conn.execute("INSERT INTO consumed VALUES (%s)", (event.event_id,))

    with pytest.raises(psycopg.errors.CheckViolation, match="block_completion"):
        store.deliver_next_event(record)
    assert query(db, "SELECT * FROM consumed") == []
    with psycopg.connect(db) as conn:
        conn.execute("ALTER TABLE outbox_events DROP CONSTRAINT block_completion")

    assert store.deliver_next_event(record) == "delivered"
    assert query(db, "SELECT * FROM consumed") == query(
        db, "SELECT event_id FROM outbox_events WHERE outcome = 'delivered'"
    )
    assert store.deliver_next_event(pytest.fail) == "empty"


def test_outbox_interrupted_transaction_can_be_reclaimed(db):
    store = PostgresLeaseStore(db)
    store.reserve(request())
    seen = []

    def interrupt(conn, event):
        seen.append(event.event_id)
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        store.deliver_next_event(interrupt)

    assert (
        PostgresLeaseStore(db).deliver_next_event(lambda conn, event: seen.append(event.event_id))
        == "delivered"
    )
    assert seen[0] == seen[1]


def test_outbox_discards_expired_reservation_and_delivers_reaped_closure(db):
    store = PostgresLeaseStore(db)
    lease = store.reserve(request())
    with psycopg.connect(db) as conn:
        conn.execute("UPDATE resource_leases SET expires_at = clock_timestamp() - interval '6 sec'")
    assert store.deliver_next_event(pytest.fail) == "discarded"
    assert store.deliver_next_event(pytest.fail) == "empty"

    closed = store.reap_expired(lease.key, lease.fencing_token)
    seen = []
    assert store.deliver_next_event(lambda conn, event: seen.append(event)) == "delivered"
    assert [(event.event_type, event.lease) for event in seen] == [("closed", closed)]


def test_outbox_revalidates_original_attempt_after_stop_and_renewal(db):
    store = PostgresLeaseStore(db)
    original = store.reserve(request())
    closed = store.confirm_stopped(original.key, original.fencing_token)
    new = store.reserve(request(attempt=2))
    renewed = store.renew(new.key, new.fencing_token, revision=1, ttl_seconds=60)
    seen = []

    assert store.deliver_next_event(pytest.fail) == "discarded"
    for _ in range(2):
        assert store.deliver_next_event(lambda conn, event: seen.append(event)) == "delivered"
    assert [(event.event_type, event.lease) for event in seen] == [
        ("closed", closed),
        ("reserved", renewed),
    ]


def test_runner_gateway_authentication_and_fenced_reconciliation(db, tmp_path, monkeypatch):
    import ssl
    from contextlib import ExitStack
    from hashlib import sha256

    import grpc
    from pts_platform import runner_gateway
    from pts_platform.runner_proto import runner_pb2 as wire
    from pts_platform.runner_proto.runner_pb2_grpc import RunnerGatewayStub
    from runner_tls import certificates

    runner_ca, gateway_ca, pair = certificates(tmp_path)

    def fingerprint(name):
        return sha256(ssl.PEM_cert_to_DER_cert(pair[name][1].decode("ascii"))).hexdigest()

    store = PostgresLeaseStore(db)
    monkeypatch.setattr(runner_gateway, "PAGE_SIZE", 1)
    first = store.reserve(request(accounts=1))
    second = store.reserve(request("s2"))
    other = store.reserve(request("s3", node="n2"))
    server, port = runner_gateway.create_server(
        store,
        "127.0.0.1:0",
        server_key=pair["server"][0],
        server_chain=pair["server"][1],
        runner_ca=runner_ca,
        certificate_nodes={fingerprint("n1"): "n1", fingerprint("n2"): "n2"},
    )
    server.start()
    try:
        with ExitStack() as channels:

            def connect(name=None):
                key, certificate = pair[name] if name else (None, None)
                credentials = grpc.ssl_channel_credentials(gateway_ca, key, certificate)
                channel = channels.enter_context(
                    grpc.secure_channel(f"localhost:{port}", credentials)
                )
                return RunnerGatewayStub(channel)

            def register(client, node):
                return client.Register(
                    wire.RegisterRequest(node_id=node, node_name=node, agent_version="1"),
                    timeout=3,
                )

            def reject(method, message, status):
                with pytest.raises(grpc.RpcError) as exc:
                    method(message, timeout=3)
                assert exc.value.code() == status

            idle = wire.ListOpenLeasesRequest()
            for unauthenticated in (None, "foreign"):
                reject(
                    connect(unauthenticated).ListOpenLeases,
                    idle,
                    grpc.StatusCode.UNAVAILABLE,
                )
            reject(connect("unknown").ListOpenLeases, idle, grpc.StatusCode.UNAUTHENTICATED)
            a, b = connect("n1"), connect("n2")
            reject(a.ListOpenLeases, idle, grpc.StatusCode.FAILED_PRECONDITION)
            reject(
                a.Register,
                wire.RegisterRequest(node_id="n2"),
                grpc.StatusCode.PERMISSION_DENIED,
            )
            assert register(a, "n1") == register(a, "n1")
            assert register(b, "n2").runner_id == "n2"

            first_page = a.ListOpenLeases(idle, timeout=3)
            assert len(first_page.leases) == 1
            lease = first_page.leases[0]
            assert lease.expires_at.ToDatetime(tzinfo=first.expires_at.tzinfo) == first.expires_at
            assert lease.key == wire.LeaseKey(**first.key.model_dump())
            assert lease.revision == first.revision
            assert first_page.next_after_fencing_token == first.fencing_token
            second_page = a.ListOpenLeases(
                wire.ListOpenLeasesRequest(after_fencing_token=first_page.next_after_fencing_token),
                timeout=3,
            )
            assert [item.fencing_token for item in second_page.leases] == [second.fencing_token]
            assert second_page.next_after_fencing_token == 0
            assert [item.fencing_token for item in b.ListOpenLeases(idle, timeout=3).leases] == [
                other.fencing_token
            ]

            confirmation = wire.ConfirmStoppedRequest(
                key=lease.key,
                fencing_token=first.fencing_token,
            )
            reject(b.ConfirmStopped, confirmation, grpc.StatusCode.PERMISSION_DENIED)
            invalid = wire.ConfirmStoppedRequest(key=lease.key, fencing_token=second.fencing_token)
            reject(a.ConfirmStopped, invalid, grpc.StatusCode.FAILED_PRECONDITION)
            assert store.get(first.key).status == "active"
            a.ConfirmStopped(confirmation, timeout=3)
            reconnected = connect("n1")
            assert register(reconnected, "n1").runner_id == "n1"
            reconnected.ConfirmStopped(confirmation, timeout=3)
            assert reconnected.ListOpenLeases(idle, timeout=3).leases[0].key.shard_id == "s2"
            assert store.get(second.key).status == "active"
            assert query(
                db,
                "SELECT count(*) FROM outbox_events WHERE event_type = 'closed'",
            ) == [(1,)]
    finally:
        server.stop(0).wait()


def test_runner_commands_deliver_concurrently_and_replay_until_owned_ack(db):
    store = PostgresLeaseStore(db)
    first = store.reserve(request())
    second = store.reserve(request("s2", node="n2"))
    for node in ("n1", "n2"):
        store.register_runner(RunnerRegistration(node_id=node, node_name=node, agent_version="1"))
        assert store.list_runner_commands(node) == ()

    ready = Barrier(2)

    def deliver():
        ready.wait(timeout=3)
        return PostgresLeaseStore(db).deliver_runner_command()

    with ThreadPoolExecutor(max_workers=2) as pool:
        consumers = [pool.submit(deliver) for _ in range(2)]
        assert [job.result(timeout=10) for job in consumers] == ["delivered", "delivered"]

    restarted = PostgresLeaseStore(db)
    assert restarted.deliver_runner_command() == "empty"
    (one,) = restarted.list_runner_commands("n1")
    (two,) = restarted.list_runner_commands("n2")
    assert one.command_id != two.command_id
    assert one.event_type == two.event_type == "reserved"
    assert (one.lease.key, one.lease.fencing_token) == (first.key, first.fencing_token)
    assert (two.lease.key, two.lease.fencing_token) == (second.key, second.fencing_token)
    with pytest.raises(LeaseError, match="RUNNER_COMMAND_NOT_FOUND"):
        restarted.ack_runner_command("n2", one.command_id)
    with pytest.raises(LeaseError, match="RUNNER_NOT_REGISTERED"):
        restarted.list_runner_commands("n3")

    restarted.ack_runner_command("n1", one.command_id)
    before = query(
        db, "SELECT acknowledged_at FROM runner_commands WHERE event_id = %s", (one.command_id,)
    )
    store.ack_runner_command("n1", one.command_id)
    assert (
        query(
            db, "SELECT acknowledged_at FROM runner_commands WHERE event_id = %s", (one.command_id,)
        )
        == before
    )
    assert store.list_runner_commands("n1") == ()
    assert store.list_runner_commands("n2") == (two,)
    assert store.get(first.key).status == "active"


def test_dataset_command_survives_restart_and_uses_current_lease(db):
    policy = ReadPolicy(order="random", seed=123456789012345678901234567890)
    demand = request(rows=2, accounts=1, read_policy=policy)
    store = PostgresLeaseStore(db)
    register_runner(store)
    register_runner(store, "n2")
    grant = store.reserve(demand)
    assert PostgresLeaseStore(db).reserve(demand) == grant

    restarted = PostgresLeaseStore(db)
    assert restarted.deliver_runner_command() == "delivered"
    (command,) = restarted.list_runner_commands("n1")
    assert command.event_type == "reserved"
    assert command.lease.key == grant.key
    assert command.lease.fencing_token == grant.fencing_token
    assert command.dataset_input.allocation == grant.allocation
    assert command.dataset_input.read_policy == policy
    assert set(command.dataset_input.model_dump()) == {"allocation", "read_policy"}
    assert restarted.list_runner_commands("n1", include_dataset_commands=False) == ()
    assert restarted.list_runner_commands("n2") == ()
    with pytest.raises(LeaseError, match="RUNNER_COMMAND_NOT_FOUND"):
        restarted.ack_runner_command("n2", command.command_id)
    assert PostgresLeaseStore(db).list_runner_commands("n1") == (command,)
    assert restarted.deliver_runner_command() == "empty"

    renewed = restarted.renew(grant.key, grant.fencing_token, revision=1, ttl_seconds=30)
    (replay,) = PostgresLeaseStore(db).list_runner_commands("n1")
    assert replay.command_id == command.command_id
    assert replay.dataset_input == command.dataset_input
    assert (replay.lease.revision, replay.lease.expires_at) == (1, renewed.expires_at)
    restarted.ack_runner_command("n1", command.command_id)
    assert PostgresLeaseStore(db).list_runner_commands("n1") == ()


def test_dataset_input_rolls_back_on_outbox_insert_failure(db):
    with psycopg.connect(db) as conn:
        conn.execute("""
            CREATE FUNCTION reject_reserved_test() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM dataset_allocations
                    WHERE fencing_token = NEW.fencing_token AND read_policy->>'seed' = '7'
                ) THEN
                    RAISE EXCEPTION 'dataset policy missing before outbox insertion';
                END IF;
                RAISE check_violation USING MESSAGE = 'forced outbox failure';
            END
            $$;
            CREATE TRIGGER reject_reserved_test BEFORE INSERT ON outbox_events
            FOR EACH ROW EXECUTE FUNCTION reject_reserved_test();
        """)
    store = PostgresLeaseStore(db)
    demand = request(rows=3, accounts=1, read_policy=ReadPolicy(order="random", seed=7))
    with pytest.raises(psycopg.errors.CheckViolation, match="forced outbox failure"):
        store.reserve(demand)
    assert query(db, "SELECT next_row FROM dataset_versions") == [(0,)]
    for table in ("resource_leases", "dataset_allocations", "account_leases", "outbox_events"):
        assert query(db, sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))) == [(0,)]
    with psycopg.connect(db) as conn:
        conn.execute("DROP TRIGGER reject_reserved_test ON outbox_events")
    assert store.reserve(demand).allocation.start_row == 0


def test_dataset_commands_filter_expiry_before_and_after_delivery(db):
    store = PostgresLeaseStore(db)
    register_runner(store)
    policy = ReadPolicy()
    expired = store.reserve(request(rows=1, read_policy=policy))
    staged = store.reserve(request("s2", rows=1, read_policy=policy))
    closed = store.reserve(request("s3", rows=1, read_policy=policy))
    expire_sql = (
        "UPDATE resource_leases SET expires_at = clock_timestamp() "
        "WHERE fencing_token = %s RETURNING fencing_token"
    )
    query(db, expire_sql, (expired.fencing_token,))
    assert store.deliver_runner_command() == "discarded"
    assert store.deliver_runner_command() == "delivered"
    assert store.deliver_runner_command() == "delivered"
    assert [item.lease.fencing_token for item in store.list_runner_commands("n1")] == [
        staged.fencing_token,
        closed.fencing_token,
    ]
    _, pending_close = store.list_runner_commands("n1")
    query(db, expire_sql, (staged.fencing_token,))
    store.confirm_runner_stopped("n1", closed.key, closed.fencing_token)
    with pytest.raises(LeaseError, match="RUNNER_COMMAND_STALE"):
        store.ack_runner_command("n1", pending_close.command_id)
    assert store.list_runner_commands("n1") == ()
    assert store.deliver_runner_command() == "delivered"
    (closure,) = store.list_runner_commands("n1")
    assert closure.event_type == "closed"
    assert closure.lease.fencing_token == closed.fencing_token
    assert closure.dataset_input is None
    assert store.list_runner_commands("n1", include_dataset_commands=False) == (closure,)


@pytest.mark.parametrize("db", ["0005_parameter_dataset_versions"], indirect=True)
def test_dataset_input_migration_keeps_old_command_and_ack_identity(db):
    store = PostgresLeaseStore(db)
    register_runner(store)
    # A policy-bearing reservation from the previous release stored only the request digest.
    demand = request(rows=2, read_policy=ReadPolicy(order="random", seed=1))
    seeded = legacy_reservation(db, demand)
    with psycopg.connect(db) as conn:
        conn.execute(
            """
            INSERT INTO dataset_allocations VALUES (%s, 'p', 'd', 1, %s, %s, 10, 0, 2)
            """,
            (seeded.fencing_token, REF.content_sha256, REF.schema_sha256),
        )
        conn.execute("UPDATE dataset_versions SET next_row = 2")
        (event_id,) = conn.execute(
            "UPDATE outbox_events SET completed_at = clock_timestamp(), outcome = 'delivered' "
            "RETURNING event_id"
        ).fetchone()
        conn.execute(
            "INSERT INTO runner_commands (event_id, node_id) VALUES (%s, 'n1')", (event_id,)
        )
    legacy_grant = store.get(demand.key)
    command.upgrade(Config(ROOT / "alembic.ini"), "head")
    assert store.reserve(demand) == legacy_grant
    (notice,) = store.list_runner_commands("n1", include_dataset_commands=False)
    assert notice.command_id == event_id
    assert notice.lease.fencing_token == legacy_grant.fencing_token
    assert notice.dataset_input is None
    store.ack_runner_command("n1", event_id)
    assert store.list_runner_commands("n1") == ()


@pytest.mark.parametrize("action", ["stop_run", "stop_chain"])
def test_dataset_exhaustion_closes_and_stops_only_its_scope(db, action):
    store = PostgresLeaseStore(db)
    store.register_runner(RunnerRegistration(node_id="n1", node_name="one", agent_version="v1"))
    store.register_runner(RunnerRegistration(node_id="n2", node_name="two", agent_version="v1"))
    policy = ReadPolicy(exhaustion=action)
    source = store.reserve(request(rows=1, accounts=1, read_policy=policy, chain_id="chain"))
    sibling = store.reserve(request("s2", node="n2", chain_id="chain"))
    next_run = store.reserve(request(run="next", node="n2", chain_id="chain"))
    other = store.reserve(request(project="other", node="n3", chain_id="chain"))
    for _ in range(4):
        assert store.deliver_runner_command() == "delivered"

    with pytest.raises(LeaseError, match="RUNNER_LEASE_MISMATCH"):
        store.confirm_runner_stopped("n2", source.key, source.fencing_token, exhaustion=action)
    with pytest.raises(LeaseError, match="STALE_FENCE"):
        store.confirm_runner_stopped("n1", source.key, source.fencing_token + 1, exhaustion=action)
    with pytest.raises(LeaseError, match="DATASET_EXHAUSTION_MISMATCH"):
        wrong = "stop_run" if action == "stop_chain" else "stop_chain"
        store.confirm_runner_stopped("n1", source.key, source.fencing_token, exhaustion=wrong)
    assert store.get(source.key).status == "active"

    for _ in range(2):
        result = store.confirm_runner_stopped(
            "n1", source.key, source.fencing_token, exhaustion=action
        )
        assert result.status == "stopped"
    assert query(db, "SELECT status FROM account_leases") == [("quarantined",)]
    assert store.get(sibling.key).status == "active"
    assert store.get(other.key).status == "active"
    with pytest.raises(LeaseError, match="SCOPE_STOPPED"):
        store.reserve(request("future", chain_id="chain"))
    with pytest.raises(LeaseError, match="SCOPE_STOPPED"):
        store.renew(sibling.key, sibling.fencing_token, revision=1, ttl_seconds=15)

    if action == "stop_chain":
        with pytest.raises(LeaseError, match="SCOPE_STOPPED"):
            store.reserve(request(run="future", chain_id="chain"))
        expected = {sibling.fencing_token, next_run.fencing_token}
    else:
        store.renew(next_run.key, next_run.fencing_token, revision=1, ttl_seconds=15)
        expected = {sibling.fencing_token}
    while store.deliver_runner_command() != "empty":
        pass
    commands = store.list_runner_commands("n2")
    assert {
        cmd.lease.fencing_token for cmd in commands if cmd.event_type == "stop_requested"
    } == expected
    assert (
        not {
            cmd.lease.fencing_token
            for cmd in store.list_runner_commands("n2", include_stop_requests=False)
        }
        & expected
    )
    store.confirm_runner_stopped("n2", sibling.key, sibling.fencing_token)
    assert store.get(sibling.key).status == "stopped"
    assert query(db, "SELECT count(*) FROM outbox_events WHERE event_type = 'closed'") == [(2,)]


def test_exhaustion_cannot_change_scope_after_reclaim_or_change_run_membership(db):
    store = PostgresLeaseStore(db)
    store.register_runner(RunnerRegistration(node_id="n1", node_name="one", agent_version="v1"))
    policy = ReadPolicy(exhaustion="stop_chain")
    source = store.reserve(request(rows=1, accounts=1, read_policy=policy, chain_id="chain"))
    with pytest.raises(LeaseError, match="CHAIN_MEMBERSHIP_CONFLICT"):
        store.reserve(request("s2", chain_id="different"))
    assert not store.reap_next_dataset_lease()
    assert store.get(source.key).status == "active"
    with psycopg.connect(db) as conn:
        conn.execute("UPDATE resource_leases SET expires_at = clock_timestamp() - interval '6 sec'")
    assert store.reap_next_dataset_lease()
    assert not store.reap_next_dataset_lease()
    assert store.get(source.key).status == "expired"
    assert query(db, "SELECT status FROM account_leases") == [("quarantined",)]
    store.confirm_runner_stopped("n1", source.key, source.fencing_token, exhaustion="stop_chain")
    assert store.reserve(request(attempt=2, chain_id="chain")).status == "active"


def test_chain_stop_serializes_with_new_run_and_rolls_back_as_one_transaction(db):
    store = PostgresLeaseStore(db)
    register_runner(store)
    source = store.reserve(
        request(read_policy=ReadPolicy(exhaustion="stop_chain"), rows=1, accounts=1, chain_id="c")
    )
    sibling = store.reserve(request(run="sibling", node="n3", chain_id="c"))
    with psycopg.connect(db) as conn:
        conn.execute("""
            ALTER TABLE outbox_events
            ADD CONSTRAINT reject_stop_request CHECK (event_type <> 'stop_requested')
        """)
    with pytest.raises(psycopg.errors.CheckViolation, match="reject_stop_request"):
        store.confirm_runner_stopped(
            "n1", source.key, source.fencing_token, exhaustion="stop_chain"
        )
    assert store.get(source.key).status == "active"
    assert query(db, "SELECT status FROM account_leases") == [("held",)]
    assert query(db, "SELECT event_type FROM outbox_events ORDER BY event_id") == [
        ("reserved",),
        ("reserved",),
    ]
    store.renew(sibling.key, sibling.fencing_token, revision=1, ttl_seconds=20)
    with psycopg.connect(db) as conn:
        conn.execute("ALTER TABLE outbox_events DROP CONSTRAINT reject_stop_request")

    ready = Barrier(2)
    candidate = request(run="candidate", node="n3", chain_id="c")

    def reserve():
        ready.wait(timeout=5)
        try:
            return store.reserve(candidate)
        except LeaseError as error:
            assert error.code == "SCOPE_STOPPED"
            return None

    with ThreadPoolExecutor(max_workers=1) as pool:
        submitted = pool.submit(reserve)
        ready.wait(timeout=5)
        store.confirm_runner_stopped(
            "n1", source.key, source.fencing_token, exhaustion="stop_chain"
        )
        placed = submitted.result(timeout=5)
    fences = {sibling.fencing_token}
    if placed is not None:
        fences.add(placed.fencing_token)
    assert {
        fence
        for (fence,) in query(
            db, "SELECT fencing_token FROM outbox_events WHERE event_type = 'stop_requested'"
        )
    } == fences
    with pytest.raises(LeaseError, match="SCOPE_STOPPED"):
        store.reserve(candidate)


def test_runner_commands_drop_stale_reservations_but_keep_original_close(db):
    from pts_platform.runner_command_worker import run_worker

    store = PostgresLeaseStore(db)
    store.register_runner(RunnerRegistration(node_id="n1", node_name="runner", agent_version="1"))
    first = store.reserve(request())
    expiring = store.reserve(request("s2"))
    assert store.deliver_runner_command() == "delivered"
    assert store.deliver_runner_command() == "delivered"
    assert len(store.list_runner_commands("n1")) == 2
    query(
        db,
        "UPDATE resource_leases SET expires_at = clock_timestamp() "
        "WHERE fencing_token = %s RETURNING fencing_token",
        (expiring.fencing_token,),
    )
    store.confirm_runner_stopped("n1", first.key, first.fencing_token)
    assert store.list_runner_commands("n1") == ()
    replacement = store.reserve(request(attempt=2))
    stop = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(run_worker, store, stop, poll_interval=0.01)
        try:
            for _ in range(200):
                pending = store.list_runner_commands("n1")
                if len(pending) == 2:
                    break
                stop.wait(0.01)
        finally:
            stop.set()
            worker.result(timeout=10)

    closed, reserved = pending
    assert closed.event_type == "closed"
    assert (closed.lease.key, closed.lease.fencing_token) == (first.key, first.fencing_token)
    assert reserved.event_type == "reserved"
    assert reserved.lease.fencing_token == replacement.fencing_token
    assert query(
        db,
        "SELECT e.fencing_token FROM runner_commands c "
        "JOIN outbox_events e ON e.event_id = c.event_id WHERE c.superseded",
    ) == [(first.fencing_token,)]
    assert store.get(expiring.key).status == "active"


@pytest.mark.parametrize("db", ["0003_outbox_delivery"], indirect=True)
def test_runner_command_migration_backfills_only_applicable_deliveries(db):
    store = PostgresLeaseStore(db)
    store.register_runner(RunnerRegistration(node_id="n1", node_name="runner", agent_version="1"))
    stale = legacy_reservation(db, request(), closed=True)
    fresh = legacy_reservation(db, request("s2"))
    with psycopg.connect(db) as conn:
        conn.execute(
            "UPDATE outbox_events SET completed_at = clock_timestamp(), outcome = 'delivered'"
        )
    pending = legacy_reservation(db, request(attempt=2))
    command.upgrade(Config(ROOT / "alembic.ini"), "head")

    before = store.list_runner_commands("n1")
    assert {(item.event_type, item.lease.fencing_token) for item in before} == {
        ("reserved", fresh.fencing_token),
        ("closed", stale.fencing_token),
    }
    assert store.deliver_runner_command() == "delivered"
    assert store.list_runner_commands("n1")[-1].lease.fencing_token == pending.fencing_token


def test_runner_control_stream_replays_until_authenticated_ack(db, tmp_path, monkeypatch):
    import ssl
    from hashlib import sha256

    import grpc
    from google.protobuf.empty_pb2 import Empty
    from pts_platform import runner_gateway
    from pts_platform.runner_proto import runner_pb2 as wire
    from pts_platform.runner_proto.runner_pb2_grpc import RunnerGatewayStub
    from runner_tls import certificates

    monkeypatch.setattr(runner_gateway, "MAX_CONTROL_STREAMS", 1)
    ca, root, pair = certificates(tmp_path)
    store = PostgresLeaseStore(db)
    policy = ReadPolicy(mode="unique", exhaustion="stop_chain", order="random", seed=-(2**120))
    dataset = store.reserve(request("dataset", rows=1, read_policy=policy))
    first = store.reserve(request())
    second = store.reserve(request("s2"))
    peer = store.reserve(request("s3", node="n2"))
    for _ in range(4):
        assert store.deliver_runner_command() == "delivered"
    nodes = {
        sha256(ssl.PEM_cert_to_DER_cert(pair[node][1].decode("ascii"))).hexdigest(): node
        for node in ("n1", "n2")
    }
    server, port = runner_gateway.create_server(
        store,
        "127.0.0.1:0",
        server_key=pair["server"][0],
        server_chain=pair["server"][1],
        runner_ca=ca,
        certificate_nodes=nodes,
    )
    server.start()
    ready = wire.RunnerEvent(ready=Empty())
    capable = wire.RunnerEvent(
        ready=Empty(), capabilities=[wire.RUNNER_CAPABILITY_DATASET_INPUT_V1]
    )

    def secure(node):
        return grpc.secure_channel(
            f"localhost:{port}", grpc.ssl_channel_credentials(root, *pair[node])
        )

    try:
        with secure("n1") as conn, secure("n2") as other:
            stubs = [RunnerGatewayStub(conn), RunnerGatewayStub(other)]
            a, b = stubs
            unregistered = a.Connect(iter((ready,)), timeout=3)
            with pytest.raises(grpc.RpcError) as exc:
                next(unregistered)
            assert exc.value.code() == grpc.StatusCode.FAILED_PRECONDITION
            for stub, node in zip(stubs, ("n1", "n2"), strict=True):
                stub.Register(
                    wire.RegisterRequest(node_id=node, node_name=node, agent_version="1"), timeout=3
                )

            peer_stream = b.Connect(iter((capable,)), timeout=5)
            peer_notice = next(peer_stream)
            assert peer_notice.lease.fencing_token == peer.fencing_token
            assert not peer_notice.HasField("dataset_input")
            assert list(peer_stream) == []
            dataset_cmd, first_cmd, second_cmd = store.list_runner_commands("n1")
            assert dataset_cmd.lease.fencing_token == dataset.fencing_token
            assert dataset_cmd.dataset_input is not None
            first_id, second_id = first_cmd.command_id, second_cmd.command_id

            def wrong():
                yield ready
                yield wire.RunnerEvent(ack_command_id=dataset_cmd.command_id)

            stream = a.Connect(wrong(), timeout=5)
            original = next(stream)
            assert original.command_id == first_id
            assert original.notice_type == wire.LEASE_NOTICE_TYPE_RESERVED
            assert original.lease.fencing_token == first.fencing_token
            assert original.lease.key == wire.LeaseKey(**first.key.model_dump())
            with pytest.raises(grpc.RpcError) as exc:
                next(stream)
            assert exc.value.code() == grpc.StatusCode.INVALID_ARGUMENT

            stream = a.Connect(iter((ready,)), timeout=5)
            assert next(stream) == original
            assert not original.HasField("dataset_input")
            assert list(stream) == []
            assert [item.command_id for item in store.list_runner_commands("n1")] == [
                dataset_cmd.command_id,
                first_id,
                second_id,
            ]

            awaiting_ack = Event()

            def acknowledgements():
                yield ready
                yield wire.RunnerEvent(ack_command_id=first_id)
                awaiting_ack.wait(5)

            stream = a.Connect(acknowledgements(), timeout=5)
            try:
                assert next(stream) == original
                next_command = next(stream)
                assert next_command.command_id == second_id
                assert next_command.lease.fencing_token == second.fencing_token
                crowded = b.Connect(iter((ready,)), timeout=3)
                with pytest.raises(grpc.RpcError) as exc:
                    next(crowded)
                assert exc.value.code() == grpc.StatusCode.RESOURCE_EXHAUSTED
                assert len(a.ListOpenLeases(wire.ListOpenLeasesRequest(), timeout=3).leases) == 3
                assert [item.command_id for item in store.list_runner_commands("n1")] == [
                    dataset_cmd.command_id,
                    second_id,
                ]
                awaiting_ack.set()
                assert list(stream) == []
            finally:
                stream.cancel()
                awaiting_ack.set()
            stream = a.Connect(iter((capable,)), timeout=5)
            delivered = next(stream)
            assert list(stream) == []
            assert delivered.command_id == dataset_cmd.command_id
            assert delivered.lease.fencing_token == dataset.fencing_token
            assert delivered.dataset_input == wire.DatasetInput(
                ref=wire.DatasetReference(**REF.model_dump()),
                start_row=dataset.allocation.start_row,
                end_row=dataset.allocation.end_row,
                read_policy=wire.DatasetReadPolicy(
                    mode="unique", exhaustion="stop_chain", order="random", seed=str(policy.seed)
                ),
            )

            renewed = store.renew(dataset.key, dataset.fencing_token, revision=1, ttl_seconds=30)

            def late_ack():
                yield capable
                expire.wait(5)
                yield wire.RunnerEvent(ack_command_id=dataset_cmd.command_id)

            expire = Event()
            stream = a.Connect(late_ack(), timeout=5)
            try:
                replay = next(stream)
                assert replay.command_id == delivered.command_id
                assert replay.dataset_input == delivered.dataset_input
                assert replay.lease.revision == 1
                assert replay.lease.expires_at.ToDatetime(tzinfo=renewed.expires_at.tzinfo) == (
                    renewed.expires_at
                )
                query(
                    db,
                    "UPDATE resource_leases SET expires_at = clock_timestamp() "
                    "WHERE fencing_token = %s RETURNING fencing_token",
                    (dataset.fencing_token,),
                )
                expire.set()
                with pytest.raises(grpc.RpcError) as exc:
                    next(stream)
                assert exc.value.code() == grpc.StatusCode.FAILED_PRECONDITION
                assert exc.value.details() == "RUNNER_COMMAND_STALE"
                assert query(
                    db,
                    "SELECT acknowledged_at FROM runner_commands WHERE event_id = %s",
                    (dataset_cmd.command_id,),
                ) == [(None,)]
            finally:
                stream.cancel()
                expire.set()
            stream = a.Connect(iter((capable,)), timeout=5)
            assert next(stream).command_id == second_id
            assert list(stream) == []

    finally:
        server.stop(0).wait()


def test_telemetry_gateway_authorizes_and_replays_through_storage_faults(db, tmp_path):
    import ssl
    from hashlib import sha256

    import grpc
    from clickhouse_connect.driver.exceptions import DatabaseError, OperationalError
    from pts_platform.ingest import BatchKey, IngestScope, TelemetryIngest
    from pts_platform.runner_spool import RunnerSpool
    from pts_platform.telemetry_gateway import TelemetryUpload, create_telemetry_server
    from runner_tls import certificates
    from test_clickhouse_ingest import batch, isolated_clickhouse, wire

    clickhouse_dsn = os.getenv("PTS_TEST_CLICKHOUSE_DSN")
    if not clickhouse_dsn:
        pytest.skip("PTS_TEST_CLICKHOUSE_DSN is required for dual database integration")
    store = PostgresLeaseStore(db)
    owned = store.reserve(request())
    peer = store.reserve(request("s2", node="n2"))
    for node in ("n1", "n2"):
        store.register_runner(RunnerRegistration(node_id=node, node_name=node, agent_version="1"))
    store.confirm_runner_stopped("n1", owned.key, owned.fencing_token)
    ca, root, pair = certificates(tmp_path)
    nodes = {
        sha256(ssl.PEM_cert_to_DER_cert(pair[node][1].decode("ascii"))).hexdigest(): node
        for node in ("n1", "n2")
    }
    scope = IngestScope(project_id="p", run_id="r", workload_id="w")
    valid, other = (
        batch(project="p", run="r", workload="w", shard=lease.key.shard_id)
        for lease in (owned, peer)
    )

    class LoseFirstAck(TelemetryIngest):
        lost = False

        def accept(self, *args, **kwargs):
            keys = super().accept(*args, **kwargs)
            if not self.lost:
                self.lost = True
                raise OperationalError("response lost after insert")
            return keys

    with isolated_clickhouse(clickhouse_dsn) as clickhouse:
        ingest = LoseFirstAck(clickhouse)
        clickhouse.command("SYSTEM STOP MERGES perf_metric_batches")
        server, port = create_telemetry_server(
            store,
            ingest,
            "127.0.0.1:0",
            server_key=pair["server"][0],
            server_chain=pair["server"][1],
            runner_ca=ca,
            certificate_nodes=nodes,
        )
        server.start()
        try:

            def connect(node):
                credentials = grpc.ssl_channel_credentials(root, *pair[node])
                return grpc.secure_channel(f"localhost:{port}", credentials)

            with connect("unknown") as channel:
                with pytest.raises(grpc.RpcError) as error:
                    TelemetryUpload(channel)(scope, wire(valid), encoding="identity")
                assert error.value.code() == grpc.StatusCode.UNAUTHENTICATED
            with connect("n1") as channel:
                upload = TelemetryUpload(channel)
                with pytest.raises(grpc.RpcError) as error:
                    upload(scope, wire(valid, other), encoding="identity")
                assert error.value.code() == grpc.StatusCode.PERMISSION_DENIED
                assert clickhouse.query("SELECT count() FROM perf_metric_batches").first_row == (0,)

                spool_path = tmp_path / "spool.sqlite"
                spool = RunnerSpool(spool_path)
                spool.enqueue(valid)
                with pytest.raises(grpc.RpcError) as error:
                    spool.upload_once(upload)
                assert error.value.code() == grpc.StatusCode.UNAVAILABLE
                assert clickhouse.query("SELECT count() FROM perf_metric_batches").first_row == (1,)
            with connect("n1") as channel:
                reopened = RunnerSpool(spool_path)
                upload = TelemetryUpload(channel)
                assert reopened.upload_once(upload) == (BatchKey.from_batch(valid),)
                assert reopened.upload_once(upload) == ()
                assert clickhouse.query("SELECT count() FROM perf_metric_batches").first_row == (2,)
                assert ingest.report(scope).sent == valid.points[0].sent

                clickhouse.command(
                    "ALTER TABLE perf_metric_batches MODIFY SETTING "
                    "parts_to_delay_insert = 0, parts_to_throw_insert = 2"
                )
                pending = batch(2, project="p", run="r", workload="w", shard=valid.shard_id)
                with pytest.raises(DatabaseError, match="TOO_MANY_PARTS"):
                    ingest.accept(scope, wire(pending))
                reopened.enqueue(pending)
                with pytest.raises(grpc.RpcError) as error:
                    reopened.upload_once(upload)
                assert error.value.code() == grpc.StatusCode.UNAVAILABLE
                assert error.value.details() == "TELEMETRY_STORAGE_UNAVAILABLE"
                assert clickhouse.query("SELECT count() FROM perf_metric_batches").first_row == (2,)

            clickhouse.command("SYSTEM START MERGES perf_metric_batches")
            clickhouse.command("OPTIMIZE TABLE perf_metric_batches FINAL")
            with connect("n1") as channel:
                recovered = RunnerSpool(spool_path)
                upload = TelemetryUpload(channel)
                assert recovered.upload_once(upload) == (BatchKey.from_batch(pending),)
                assert recovered.upload_once(upload) == ()
                report = ingest.report(scope)
                assert (report.sent, report.watermark, report.incomplete) == (
                    4,
                    pending.watermark,
                    False,
                )
        finally:
            server.stop(0).wait()


def test_native_runner_receives_dataset_and_acks_replay(db, tmp_path, monkeypatch):
    import json
    import sys
    from random import Random

    from runner_deployment import Deployment, eventually

    go = os.getenv("PTS_TEST_GO")
    if not go:
        pytest.skip("PTS_TEST_GO is required for the native deployment regression")
    store = PostgresLeaseStore(db)
    deployment = Deployment(go, ROOT / "poc/native-executor", tmp_path, store)
    monkeypatch.setenv("PTS_TEST_DATASET_PYTHON", sys.executable)
    monkeypatch.setenv("PTS_RUNNER_DATASET_DSN", db)
    versions = PostgresDatasetVersionStore(db)
    definition = DatasetDefinition(
        project_id="p", dataset_id="d", version=1, format="csv", columns=COLUMNS
    )
    metadata = versions.upload("p", definition, b"account\nold-0\nold-1\nold-2\nold-3\n")
    versions.upload("p", definition.model_copy(update={"version": 2}), b"account\nnew\n")
    with psycopg.connect(db) as connection:
        connection.execute(
            "UPDATE dataset_versions SET next_row = 1, content_sha256 = %s, row_count = %s",
            (metadata.ref.content_sha256, metadata.row_count),
        )
    seed = 2**120
    expected_rows = [1, 2]
    Random(seed).shuffle(expected_rows)
    reservation = request("dataset")
    grant = store.reserve(
        reservation.model_copy(
            update={
                "ttl_seconds": 20,
                "dataset": DatasetDemand(
                    metadata=metadata,
                    rows=2,
                    read_policy=ReadPolicy(order="random", seed=seed),
                ),
            }
        )
    )
    assert store.deliver_runner_command() == "delivered"

    with deployment.gateway(), deployment.runner("dataset", dataset=True) as (runner, log, _):

        def acknowledged():
            assert runner.poll() is None, log.read_text(encoding="utf-8")
            return query(
                db, "SELECT event_id FROM runner_commands WHERE acknowledged_at IS NOT NULL"
            )

        [(command_id,)] = eventually("Go Runner did not ACK the dataset replay", acknowledged)
        lines = log.read_text(encoding="utf-8").splitlines()
        rows = [
            int(line.removeprefix("dataset row "))
            for line in lines
            if line.startswith("dataset row ")
        ]
        assert rows == expected_rows
        commands = [
            json.loads(line.removeprefix("dataset command "))
            for line in lines
            if line.startswith("dataset command ")
        ]
        assert len(commands) == 2
        assert commands[0] == commands[1]
        command = commands[0]
        assert command["commandId"] == str(command_id)
        assert command["lease"]["fencingToken"] == str(grant.fencing_token)
        assert command["lease"]["key"]["shardId"] == grant.key.shard_id
        assert command["datasetInput"] == {
            "ref": {
                "projectId": metadata.ref.project_id,
                "datasetId": metadata.ref.dataset_id,
                "version": str(metadata.ref.version),
                "contentSha256": metadata.ref.content_sha256,
                "schemaSha256": metadata.ref.schema_sha256,
            },
            "startRow": str(grant.allocation.start_row),
            "endRow": str(grant.allocation.end_row),
            "readPolicy": {
                "mode": "unique",
                "exhaustion": "stop_run",
                "order": "random",
                "seed": str(seed),
            },
        }
        assert store.get(grant.key).status == "active"


@pytest.mark.parametrize("scenario", ["replay", "reconnect", "expiry", "restart"])
def test_native_dataset_workload_consumes_allocated_rows(db, tmp_path, monkeypatch, scenario):
    import json
    import sys
    from contextlib import ExitStack
    from datetime import UTC, datetime
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from queue import Queue
    from signal import SIGCONT, SIGSTOP
    from threading import Event, Thread
    from time import sleep

    from pts_platform.runner_command_worker import run_worker
    from runner_deployment import Deployment, active_workload, eventually, process_active

    go = os.getenv("PTS_TEST_GO")
    if not go:
        pytest.skip("PTS_TEST_GO is required for the native deployment regression")
    store = PostgresLeaseStore(db)
    deployment = Deployment(go, ROOT / "poc/native-executor", tmp_path, store)
    if scenario == "replay":
        deployment.nodes.update(deployment.issue("n2", "issued-n2.pem"))
    action = "stop_run" if scenario == "reconnect" else "stop_chain"
    monkeypatch.setenv("PTS_TEST_DATASET_PYTHON", sys.executable)
    monkeypatch.setenv("PTS_RUNNER_DATASET_DSN", db)
    # A trusted workload calls a real HTTP target for each row and stops at the
    # terminal record. EOF before the terminal record fails the workload.
    (tmp_path / "dataset_workload.py").write_text(
        """\
import json
import os
import sys
from pathlib import Path
from urllib.request import Request, urlopen

Path("workload.pid").write_text(str(os.getpid()))
columns = json.loads(next(sys.stdin))["columns"]
for line in sys.stdin:
    record = json.loads(line)
    if "exhaustion" in record:
        assert record["exhaustion"] in ("stop_run", "stop_chain")
        sys.exit(0)
    data = dict(zip(columns, record["values"], strict=True), index=record["index"])
    request = Request(sys.argv[1], json.dumps(data).encode(), method="POST")
    with urlopen(request, timeout=25) as response:
        assert response.status == 204
sys.exit(1)
""",
        encoding="utf-8",
    )
    versions = PostgresDatasetVersionStore(db)
    definition = DatasetDefinition(
        project_id="p", dataset_id="native-workload", version=1, format="csv", columns=COLUMNS
    )
    metadata = versions.upload("p", definition, b"account\nold-0\nold-1\nold-2\nold-3\n")
    versions.upload("p", definition.model_copy(update={"version": 2}), b"account\nnew\n")
    reservation = request("dataset-workload", chain_id="chain", accounts=1)
    demand = DatasetDemand(metadata=metadata, rows=2, read_policy=ReadPolicy(exhaustion=action))
    prior = store.reserve(
        request("prior", node="n2", run="prior-run").model_copy(
            update={"dataset": demand.model_copy(update={"rows": 1})}
        )
    )
    assert store.deliver_runner_command() == "delivered"
    store.confirm_stopped(prior.key, prior.fencing_token)
    assert store.deliver_runner_command() == "delivered"

    traffic = Queue()
    release = Event()

    class Target(BaseHTTPRequestHandler):
        def do_POST(self):
            record = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            traffic.put(record)
            if record["index"] == 1:
                release.wait(timeout=25)
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    with (
        ThreadingHTTPServer(("127.0.0.1", 0), Target) as server,
        deployment.gateway(),
        ExitStack() as resources,
    ):
        server_thread = Thread(target=server.serve_forever)
        server_thread.start()
        try:
            grant = store.reserve(
                reservation.model_copy(
                    update={"dataset": demand, "ttl_seconds": 7 if scenario == "expiry" else 20}
                )
            )
            assert grant.allocation.start_row == 1
            assert store.deliver_runner_command() == "delivered"
            if scenario == "replay":
                sibling = store.reserve(request(run="sibling", node="n2", chain_id="chain"))
                sibling_runner, sibling_log, sibling_pids = resources.enter_context(
                    deployment.runner("sibling", sibling, node="n2")
                )
                workload_pids = eventually(
                    "sibling workload did not start", lambda: active_workload(sibling_pids)
                )[:2]
                assert store.deliver_runner_command() == "delivered"
            target = f"http://127.0.0.1:{server.server_port}"
            fence = grant.fencing_token
            pid_file = tmp_path / "dataset-workload" / f"lease-{fence}" / "workload.pid"
            with deployment.runner("dataset-workload", dataset=True, workload_host=target) as (
                runner,
                log,
                _,
            ):

                def output():
                    return log.read_text(encoding="utf-8")

                eventually(
                    "Runner did not start dataset workload",
                    lambda: "disconnected before ACK" in output(),
                )
                assert traffic.get(timeout=5) == {"index": 1, "account": "old-1"}
                pid = int(pid_file.read_text(encoding="ascii"))
                assert process_active(pid)

                def acknowledged():
                    return query(
                        db,
                        "SELECT c.acknowledged_at IS NOT NULL FROM runner_commands c "
                        "JOIN outbox_events e USING (event_id) "
                        "WHERE e.fencing_token = %s AND e.event_type = 'reserved'",
                        (fence,),
                    ) == [(True,)]

                assert not acknowledged()
                if scenario == "restart":
                    runner.kill()
                    runner.wait(timeout=5)
                    eventually(
                        "crashed Runner workload still running", lambda: not process_active(pid)
                    )
                else:
                    if scenario == "replay":
                        store.renew(grant.key, fence, revision=1, ttl_seconds=24)
                    mode = {"replay": "resume", "reconnect": "reconnect", "expiry": "wait"}[
                        scenario
                    ]
                    runner.stdin.write(f"{mode}\n")
                    runner.stdin.flush()
                    if scenario in ("replay", "reconnect"):
                        if scenario == "replay":
                            eventually("replayed workload did not ACK", acknowledged)
                        release.set()
                        assert traffic.get(timeout=5) == {"index": 2, "account": "old-2"}
                        if scenario == "replay":
                            eventually(
                                "connected Runner did not report completion",
                                lambda: store.get(grant.key).status == "stopped",
                            )
                            assert store.get(sibling.key).status == "active"
                            while store.deliver_runner_command() != "empty":
                                pass
                            eventually(
                                "sibling Runner did not confirm scope stop",
                                lambda: store.get(sibling.key).status == "stopped",
                            )
                            assert all(not process_active(pid) for pid in workload_pids)
                            sibling_runner.stdin.write("reconcile\n")
                            sibling_runner.stdin.flush()
                            assert sibling_runner.wait(timeout=5) == 0, sibling_log.read_text()
                            runner.stdin.write("finish\n")
                            runner.stdin.flush()
                    else:
                        runner.send_signal(SIGSTOP)
                        try:
                            remaining = (grant.expires_at - datetime.now(UTC)).total_seconds()
                            assert remaining > 0
                            sleep(remaining + 0.4)
                            assert runner.poll() is None
                            assert not process_active(pid)
                        finally:
                            runner.send_signal(SIGCONT)
                    assert runner.wait(timeout=12) == 0, output()
                    expected = "EXPIRED" if scenario == "expiry" else f"COMPLETED {action}"
                    assert f"dataset finished {expected}" in output()
                    assert not process_active(pid)
                    if scenario != "expiry":
                        assert store.get(grant.key).status == "stopped"
                        assert query(
                            db,
                            "SELECT dataset_exhaustion FROM resource_leases "
                            "WHERE fencing_token = %s",
                            (fence,),
                        ) == [(action,)]
                        with pytest.raises(LeaseError, match="SCOPE_STOPPED"):
                            store.reserve(request("blocked", chain_id="chain"))
            if scenario == "restart":
                with deployment.runner("dataset-workload", dataset=True, workload_host=target) as (
                    restarted,
                    log,
                    _,
                ):
                    assert restarted.wait(timeout=5) == 0, log.read_text(encoding="utf-8")
                    assert "dataset restart blocked" in log.read_text(encoding="utf-8")
                    assert int(pid_file.read_text(encoding="ascii")) == pid
                assert not acknowledged()
                assert store.get(grant.key).status == "active"
                assert not store.reap_next_dataset_lease()
                with pytest.raises(LeaseError, match="SHARD_BUSY"):
                    store.reserve(
                        reservation.model_copy(
                            update={"key": reservation.key.model_copy(update={"attempt": 2})}
                        )
                    )
                # Advance the ledger past the reclaim buffer only after verifying quarantine.
                with psycopg.connect(db) as conn:
                    conn.execute(
                        "UPDATE resource_leases "
                        "SET expires_at = clock_timestamp() - interval '6 sec' "
                        "WHERE fencing_token = %s",
                        (fence,),
                    )
                stopped = Event()
                with ThreadPoolExecutor(max_workers=1) as pool:
                    worker = pool.submit(run_worker, store, stopped, poll_interval=0.01)
                    try:
                        eventually(
                            "worker did not reclaim the old fenced lease",
                            lambda: store.get(grant.key).status == "expired",
                        )
                    finally:
                        stopped.set()
                    worker.result(timeout=5)
                assert query(db, "SELECT status FROM account_leases") == [("quarantined",)]
                assert store.reserve(request("next-shard", chain_id="chain")).status == "active"
            assert traffic.empty()
        finally:
            release.set()
            server.shutdown()
            server_thread.join()


def test_native_deployment_stops_and_reconciles(db, tmp_path):
    from contextlib import ExitStack
    from datetime import UTC, datetime
    from functools import partial
    from signal import SIGCONT, SIGSTOP
    from time import monotonic, sleep

    import grpc
    from runner_deployment import (
        Deployment,
        active_workload,
        control_proxy,
        eventually,
        kernel_control_drop,
        process_active,
    )

    go = os.getenv("PTS_TEST_GO")
    if not go:
        pytest.skip("PTS_TEST_GO is required for the native deployment regression")
    store = PostgresLeaseStore(db)
    deployment = Deployment(go, ROOT / "poc/native-executor", tmp_path, store)

    def assert_ledger_retains(lease):
        assert store.get(lease.key).status == "active"
        with pytest.raises(LeaseError, match="SHARD_BUSY"):
            store.reserve(request(lease.key.shard_id, attempt=2))

    def send(runner, action):
        runner.stdin.write(f"{action}\n")
        runner.stdin.flush()

    def assert_exit(runner, log):
        assert runner.wait(timeout=5) == 0, log.read_text(encoding="utf-8")

    def start(shard, ttl):
        lease = store.reserve(request(shard).model_copy(update={"ttl_seconds": ttl}))
        assert lease.revision == 0
        while store.deliver_runner_command() != "empty":
            pass
        return lease

    def assert_ready(runner, log, pids):
        def ready():
            assert runner.poll() is None, log.read_text(encoding="utf-8")
            return active_workload(pids)

        processes = eventually("Runner workload and child did not start", ready)
        eventually(
            "Runner did not ACK the reservation",
            lambda: query(db, "SELECT count(*) FROM runner_commands WHERE acknowledged_at IS NULL")
            == [(0,)],
        )
        return processes

    def assert_expired(log, processes):
        def expiry():
            return next(
                (
                    line
                    for line in log.read_text(encoding="utf-8").splitlines()
                    if line.startswith("local EXPIRED ")
                ),
                None,
            )

        line = eventually("Runner did not enforce local TTL", expiry, timeout=10)
        lag = int(line.split()[2].removesuffix("ms"))
        assert 0 <= lag <= 500
        assert not any(map(process_active, processes))
        return lag

    with deployment.gateway():
        normal = start("normal", 15)
        with deployment.runner("normal", normal) as (runner, log, pids):
            processes = assert_ready(runner, log, pids)
            assert_ledger_retains(normal)
            began = monotonic()
            send(runner, "stop")
            assert_exit(runner, log)
            assert "local STOPPED" in log.read_text(encoding="utf-8")
            assert not any(map(process_active, processes))
            assert store.get(normal.key).status == "stopped"
            duration = monotonic() - began
            assert duration <= 5
            print(f"normal stop and database confirmation: {duration:.3f}s")

    with ExitStack() as jobs:
        with deployment.gateway():
            lease = start("outage", 8)
            runner, log, pids = jobs.enter_context(deployment.runner("outage", lease))
            processes = assert_ready(runner, log, pids)
        eventually(
            "Runner did not observe the Gateway disconnect",
            lambda: "control disconnected" in log.read_text(encoding="utf-8"),
        )
        assert_ledger_retains(lease)
        lag = assert_expired(log, processes)
        assert_ledger_retains(lease)
        print(f"outage TTL completion after deadline: {lag}ms")
        with deployment.gateway():
            send(runner, "reconcile")
            assert_exit(runner, log)
            assert store.get(lease.key).status == "stopped"

    kernel_drop = os.getenv("PTS_TEST_KERNEL_DROP") == "1"
    with deployment.gateway(), ExitStack() as network:
        if kernel_drop:
            port = deployment.port
            fault = partial(kernel_control_drop, port)
        else:
            port, fault = network.enter_context(control_proxy(deployment.port))

        partition = start("partition", 8)
        with deployment.runner("partition", partition, port=port) as (runner, log, pids):
            processes = assert_ready(runner, log, pids)
            assert deployment.probe(port, timeout=2).runner_id == "n1"
            with fault():
                with pytest.raises(grpc.RpcError) as exc:
                    deployment.probe(port, timeout=0.5)
                assert exc.value.code() == grpc.StatusCode.DEADLINE_EXCEEDED
                if not kernel_drop:
                    assert deployment.probe(deployment.port, timeout=2).runner_id == "n1"
                assert all(map(process_active, processes))
                assert_ledger_retains(partition)
                lag = assert_expired(log, processes)
                assert "control disconnected" not in log.read_text(encoding="utf-8")
                assert_ledger_retains(partition)
                fault_name = "kernel packet loss" if kernel_drop else "silent partition"
                print(f"{fault_name} TTL completion after deadline: {lag}ms")
            assert deployment.probe(port, timeout=2).runner_id == "n1"
            send(runner, "reconcile")
            assert_exit(runner, log)
            assert store.get(partition.key).status == "stopped"

    with deployment.gateway():
        paused = start("paused", 8)
        with deployment.runner("paused", paused) as (runner, log, pids):
            workload, child, supervisor = assert_ready(runner, log, pids)
            runner.send_signal(SIGSTOP)
            try:
                stopped = eventually(
                    "Runner did not enter SIGSTOP",
                    lambda: os.waitid(os.P_PID, runner.pid, os.WSTOPPED | os.WNOHANG),
                )
                assert stopped.si_status == SIGSTOP
                assert all(map(process_active, (workload, child, supervisor)))
                assert_ledger_retains(paused)
                remaining = (paused.expires_at - datetime.now(UTC)).total_seconds() + 0.5
                sleep(max(0, remaining))
                lag = (datetime.now(UTC) - paused.expires_at).total_seconds()
                assert not any(map(process_active, (workload, child, supervisor))), (
                    f"paused Runner still had active group members at TTL +{lag:.3f}s"
                )
                print(f"paused Runner group confirmed stopped at TTL +{lag:.3f}s")
                assert_ledger_retains(paused)
                assert query(
                    db,
                    "SELECT count(*) FROM outbox_events "
                    "WHERE event_type = 'closed' AND fencing_token = %s",
                    (paused.fencing_token,),
                ) == [(0,)]
            finally:
                runner.send_signal(SIGCONT)
            assert_ledger_retains(paused)
            send(runner, "reconcile")
            assert_exit(runner, log)
            assert store.get(paused.key).status == "stopped"

    with deployment.gateway():
        crash = start("crash", 15)
        with deployment.runner("crash", crash) as (runner, log, pids):
            processes = assert_ready(runner, log, pids)
            began = monotonic()
            runner.kill()
            assert runner.wait(timeout=3) < 0
            eventually(
                "supervisor left workload processes running after Runner SIGKILL",
                lambda: not any(map(process_active, processes)),
                timeout=3,
            )
            print(f"Runner crash cleanup: {monotonic() - began:.3f}s")
        with deployment.runner("after-crash") as (runner, log, _):
            assert_exit(runner, log)
            assert_ledger_retains(crash)

    assert query(
        db,
        "SELECT fencing_token, count(*) FROM outbox_events WHERE event_type = 'closed' "
        "GROUP BY fencing_token ORDER BY fencing_token",
    ) == [
        (normal.fencing_token, 1),
        (lease.fencing_token, 1),
        (partition.fencing_token, 1),
        (paused.fencing_token, 1),
    ]
    assert store.reserve(request("outage", attempt=2)).fencing_token > lease.fencing_token
    assert store.reserve(request("partition", attempt=2)).fencing_token > partition.fencing_token
    assert store.reserve(request("paused", attempt=2)).fencing_token > paused.fencing_token


@pytest.fixture
def container_deployment(db, tmp_path):
    from runner_deployment import ContainerDeployment

    go = os.getenv("PTS_TEST_GO")
    image = os.getenv("PTS_TEST_CONTAINER_IMAGE")
    network = os.getenv("PTS_TEST_CONTAINER_NETWORK")
    database = os.getenv("PTS_TEST_CONTAINER_DATABASE")
    if not all((go, image, network, database)):
        pytest.skip("Container regression needs the Go toolchain, image, network and database host")
    store = PostgresLeaseStore(db)
    return ContainerDeployment(
        go,
        ROOT / "poc/native-executor",
        tmp_path,
        store,
        image=image,
        network=network,
        database=database,
        dsn=db,
    )


def test_native_container_deployment(db, container_deployment):
    from time import monotonic

    from runner_deployment import docker, eventually

    deployment = container_deployment
    store = deployment.store

    def start(shard, ttl):
        lease = store.reserve(request(shard).model_copy(update={"ttl_seconds": ttl}))
        while store.deliver_runner_command() != "empty":
            pass
        return lease

    def ready(container, runner, log, pids):
        def acknowledged():
            assert runner.poll() is None, log.read_text(encoding="utf-8")
            return len(deployment.workload_pids(container, pids)) == 2 and query(
                db, "SELECT count(*) FROM runner_commands WHERE acknowledged_at IS NULL"
            ) == [(0,)]

        eventually("Container Runner did not start and ACK", acknowledged)
        processes = deployment.workload_pids(container, pids)
        assert len(processes) == 2
        assert all(deployment.active(container, pid) for pid in processes)
        return processes

    def finish(runner, log, action):
        runner.stdin.write(f"{action}\n")
        runner.stdin.flush()
        assert runner.wait(timeout=5) == 0, log.read_text(encoding="utf-8")

    with deployment.gateway() as gateway, deployment.runner_container() as container:
        deployment.wait_gateway(container)
        runner_options = dict(
            target="gateway:50051", container=container, work=deployment.runner_work
        )
        normal = start("container-normal", 15)
        with deployment.runner("normal", normal, **runner_options) as (runner, log, pids):
            processes = ready(container, runner, log, pids)
            began = monotonic()
            finish(runner, log, "stop")
            assert store.get(normal.key).status == "stopped"
            elapsed = monotonic() - began
            assert elapsed <= 5
            assert not any(deployment.active(container, pid) for pid in processes)
            print(f"container normal stop and database confirmation: {elapsed:.3f}s")

        docker("restart", "--time", "2", gateway)
        deployment.wait_gateway(container)
        lease = start("container-partition", 8)
        with deployment.runner("partition", lease, **runner_options) as (runner, log, pids):
            processes = ready(container, runner, log, pids)
            with deployment.partition(container):
                assert (
                    docker("inspect", "-f", "{{len .NetworkSettings.Networks}}", container) == "0"
                )
                docker(
                    "exec",
                    gateway,
                    "python",
                    "-c",
                    "import socket; "
                    "socket.create_connection(('127.0.0.1', 50051), timeout=2).close()",
                )

                def expired():
                    return next(
                        (
                            line
                            for line in log.read_text().splitlines()
                            if line.startswith("local EXPIRED ")
                        ),
                        None,
                    )

                lag = int(
                    eventually("Container Runner missed hard TTL", expired, timeout=10)
                    .split()[2]
                    .removesuffix("ms")
                )
                assert 0 <= lag <= 500
                assert not any(deployment.active(container, pid) for pid in processes)
                assert store.get(lease.key).status == "active"
                with pytest.raises(LeaseError, match="SHARD_BUSY"):
                    store.reserve(request(lease.key.shard_id, attempt=2))
                print(f"container partition TTL completion after deadline: {lag}ms")
            finish(runner, log, "reconcile")
            assert store.get(lease.key).status == "stopped"
            assert query(
                db,
                "SELECT count(*) FROM outbox_events "
                "WHERE event_type = 'closed' AND fencing_token = %s",
                (lease.fencing_token,),
            ) == [(1,)]
            replacement = store.reserve(request(lease.key.shard_id, attempt=2))
            assert replacement.fencing_token > lease.fencing_token


@pytest.mark.parametrize("isolated_hosts", [False, True], ids=["routed", "isolated-hosts"])
def test_native_routed_container_partition(db, container_deployment, isolated_hosts):
    import json
    from contextlib import ExitStack, nullcontext
    from datetime import UTC, datetime
    from time import sleep, time

    from runner_deployment import docker, eventually

    deployment = container_deployment
    store = deployment.store
    shard = "routed-partition"

    def start(attempt, node, *, shard_id=shard, ttl=8):
        reservation = request(shard_id, attempt=attempt, node=node, rows=1)
        lease = store.reserve(reservation.model_copy(update={"ttl_seconds": ttl}))
        while store.deliver_runner_command() != "empty":
            pass
        return lease

    def rows(target):
        return [json.loads(line) for line in docker("logs", target).splitlines()]

    def identity(lease):
        return [lease.node_id, lease.key.attempt, lease.fencing_token, lease.key.shard_id]

    def assert_interleaved(target, outer, inner, *, after=0):
        outer_identity, inner_identity = identity(outer), identity(inner)

        def interleaved():
            events = [row[:4] for row in rows(target) if row[4] > after]
            positions = [index for index, event in enumerate(events) if event == outer_identity]
            return (
                len(positions) >= 2 and inner_identity in events[positions[0] + 1 : positions[-1]]
            )

        eventually(
            f"Target did not observe overlapping traffic for {outer.key} and {inner.key}",
            interleaved,
        )

    def ready(container, runner, log, pids, target, lease):
        def acknowledged():
            assert runner.poll() is None, log.read_text()
            hits = [row for row in rows(target) if row[2] == lease.fencing_token]
            assert all(row[:4] == identity(lease) for row in hits), hits
            return bool(hits) and query(
                db,
                "SELECT c.acknowledged_at IS NOT NULL FROM runner_commands c "
                "JOIN outbox_events e USING (event_id) "
                "WHERE e.event_type = 'reserved' AND e.fencing_token = %s AND c.node_id = %s",
                (lease.fencing_token, lease.node_id),
            ) == [(True,)]

        eventually(f"Attempt {lease.key.attempt} did not ACK and reach the target", acknowledged)
        pids = deployment.workload_pids(container, pids)
        assert len(pids) == 2
        assert all(deployment.active(container, pid) for pid in pids)
        return pids

    def reject_takeover(old, next_attempt, node):
        assert store.get(old.key).status == "active"
        with pytest.raises(LeaseError, match="SHARD_BUSY"):
            store.reserve(request(shard, attempt=next_attempt, node=node, rows=1))

    def close_events(lease):
        return query(
            db,
            "SELECT count(*) FROM outbox_events WHERE event_type = 'closed' AND fencing_token = %s",
            (lease.fencing_token,),
        )[0][0]

    def assert_isolated_hosts(*, gateway, primary, standby, relay, target, edge, traffic, control):
        database = json.loads(docker("network", "inspect", deployment.network))[0]
        (database_host,) = set(database["Containers"]) - {gateway}
        expected = {
            database_host: {database["Name"]},
            gateway: {database["Name"], control},
            primary: {edge, traffic},
            standby: {control, traffic},
            relay: {edge, control},
            target: {traffic},
        }
        for container, networks in expected.items():
            assert (
                set(
                    json.loads(
                        docker("inspect", "-f", "{{json .NetworkSettings.Networks}}", container)
                    )
                )
                == networks
            )
        for namespace in ("net", "pid"):
            assert len(
                {
                    docker("exec", container, "readlink", f"/proc/self/ns/{namespace}")
                    for container in expected
                }
            ) == len(expected)

    deployment.enable_routed_topology()
    with (
        deployment.routed_topology("python:3.12-alpine", isolated_hosts=isolated_hosts) as (
            edge,
            traffic,
            control,
            relay,
            target,
        ),
        deployment.gateway(control_network=control if isolated_hosts else None) as gateway,
    ):
        with (
            deployment.runner_container(network=edge, traffic=traffic) as primary,
            deployment.runner_container(node="n3", network=control, traffic=traffic) as standby,
            ExitStack() as peer_workload,
        ):
            if isolated_hosts:
                assert_isolated_hosts(
                    gateway=gateway,
                    primary=primary,
                    standby=standby,
                    relay=relay,
                    target=target,
                    edge=edge,
                    traffic=traffic,
                    control=control,
                )
            route = "relay:50051"
            deployment.wait_gateway(primary, target=route)
            deployment.wait_gateway(standby, node="n3")
            peer = None
            if isolated_hosts:
                peer = start(1, "n3", shard_id="parallel", ttl=25)
                peer_runner, peer_log, peer_pids = peer_workload.enter_context(
                    deployment.runner(
                        "parallel",
                        peer,
                        target="gateway:50051",
                        container=standby,
                        work=deployment.standby_work,
                        node="n3",
                        workload_host="target:8080",
                    )
                )
                ready(standby, peer_runner, peer_log, peer_pids, target, peer)
            first = start(1, "n1")
            with deployment.runner(
                "routed",
                first,
                target=route,
                container=primary,
                work=deployment.runner_work,
                workload_host="target:8080",
            ) as (runner, log, pids):
                processes = ready(primary, runner, log, pids, target, first)
                docker("exec", relay, "touch", "/tmp/drop-control")
                pause = deployment.paused_runner(primary, log) if isolated_hosts else nullcontext()
                with pause as paused_runner:
                    partition_started = time()
                    assert deployment.probe_container(primary, target=route) == "DEADLINE_EXCEEDED"
                    assert deployment.probe_container(standby, node="n3") == "n3"
                    eventually(
                        "Target did not receive traffic during the control partition",
                        lambda: any(
                            row[:4] == identity(first) and row[4] > partition_started
                            for row in rows(target)
                        ),
                    )
                    reject_takeover(first, 2, "n3")
                    if peer is not None:
                        assert_interleaved(target, first, peer, after=partition_started)
                    if paused_runner is not None:
                        deadline = first.expires_at.timestamp()
                        stopped = float(
                            docker(
                                "exec",
                                primary,
                                "python",
                                "/runner/runner_topology.py",
                                "observe-stop",
                                paused_runner,
                                str(deadline),
                                *(str(pid) for pid in processes),
                            )
                        )
                        lag = (stopped - deadline) * 1000
                    else:
                        line = eventually(
                            "Runner did not enforce hard TTL",
                            lambda: next(
                                (
                                    line
                                    for line in log.read_text().splitlines()
                                    if line.startswith("local EXPIRED ")
                                ),
                                None,
                            ),
                            timeout=10,
                        )
                        lag = int(line.split()[2].removesuffix("ms"))
                assert 0 <= lag <= 500
                assert "control disconnected" not in log.read_text()
                assert not any(deployment.active(primary, pid) for pid in processes)
                reject_takeover(first, 2, "n3")
                assert close_events(first) == 0
                docker("exec", relay, "rm", "/tmp/drop-control")
                deployment.wait_gateway(primary, target=route)
                runner.stdin.write("reconcile\n")
                runner.stdin.flush()
                assert runner.wait(timeout=5) == 0, log.read_text()

            assert store.get(first.key).status == "stopped"
            assert close_events(first) == 1
            second = start(2, "n3")
            assert second.fencing_token > first.fencing_token
            if peer is not None:
                allocations = [lease.allocation for lease in (peer, first, second)]
                assert all(allocation.dataset_ref == REF for allocation in allocations)
                assert [(item.start_row, item.end_row) for item in allocations] == [
                    (0, 1),
                    (1, 2),
                    (2, 3),
                ]
            with deployment.runner(
                "replacement",
                second,
                container=standby,
                target="gateway:50051",
                work=deployment.standby_work,
                node="n3",
                workload_host="target:8080",
            ) as (runner, log, pids):
                ready(standby, runner, log, pids, target, second)
                if peer is not None:
                    assert_interleaved(target, second, peer)
                    peer_runner.stdin.write("stop\n")
                    peer_runner.stdin.flush()
                    assert peer_runner.wait(timeout=5) == 0, peer_log.read_text()
                    assert store.get(peer.key).status == "stopped"
                    assert close_events(peer) == 1
                docker("kill", standby)
                assert runner.wait(timeout=5) != 0
                stopped_at = time()

        docker(
            "exec",
            target,
            "python",
            "-c",
            "from urllib.request import urlopen; "
            "assert urlopen('http://127.0.0.1:8080/health', timeout=2).status == 204",
        )
        with deployment.runner_container(node="n3", network=control, traffic=traffic) as restarted:
            deployment.wait_gateway(restarted, node="n3")
            with deployment.runner(
                "restarted",
                target="gateway:50051",
                container=restarted,
                work=deployment.standby_work,
                node="n3",
            ) as (runner, log, _):
                assert runner.wait(timeout=5) == 0, log.read_text()
            sleep(max(0, (second.expires_at - datetime.now(UTC)).total_seconds()) + 0.1)
            reject_takeover(second, 3, "n1")
            assert close_events(second) == 0

        events = rows(target)
        old_times = [row[4] for row in events if row[:4] == identity(first)]
        new_times = [row[4] for row in events if row[:4] == identity(second)]
        peer_times = [row[4] for row in events if peer is not None and row[:4] == identity(peer)]
        assert len(old_times) + len(new_times) + len(peer_times) == len(events)
        assert partition_started < max(old_times) <= first.expires_at.timestamp() + 0.5
        assert max(old_times) < min(new_times) <= max(new_times) <= stopped_at + 0.5
        last_request_ms = (max(old_times) - first.expires_at.timestamp()) * 1000
        topology = "isolated hosts" if isolated_hosts else "routed"
        print(
            f"{topology} partition hard TTL completion: {lag:.1f}ms after deadline, "
            f"last old-attempt request: {last_request_ms:.1f}ms "
            "relative to deadline"
        )
        if peer is not None:
            takeover_ms = (min(new_times) - max(old_times)) * 1000
            print(
                f"mixed-shard takeover gap: {takeover_ms:.1f}ms, peer requests: {len(peer_times)}"
            )
