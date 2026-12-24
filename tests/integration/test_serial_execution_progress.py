"""Real PostgreSQL serial progression is fenced, one-permit and receipt-idempotent."""

from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
import test_serial_plan_reservation as reservation_tests
from alembic import command as migrations
from psycopg.types.json import Jsonb
from pts_platform import runtime
from pts_platform.http_spec.draft import HttpRequestDraft
from pts_platform.http_spec.models import checksum
from pts_platform.http_spec.scenarios import SerialHttpScenarioDraft
from pts_platform.identities import manage_identity
from pts_platform.leases import LeaseKey, Resources, RunnerRegistration
from pts_platform.leases.models import LeaseError
from pts_platform.leases.plan import (
    SerialDatasetExecutionAdmissionRequest,
    SerialDatasetExecutionSelection,
)
from pts_platform.leases.serial_progress import SerialExecutionStep
from pts_platform.scheduler import reserve_dataset_plan

jobs = reservation_tests.jobs
deployment = reservation_tests.deployment
serial_reservation = reservation_tests.serial_reservation


@pytest.fixture
def progress(serial_reservation):
    item = serial_reservation
    grant = item["reserve"]()
    assert item["ledger"].deliver_runner_command() == "delivered"
    (command,) = item["ledger"].list_staged_serial_commands("n")

    def step(row=0, number=1, revision=0):
        return SerialExecutionStep(
            plan_sha256=item["approval"].plan_sha256,
            row_index=row,
            step_number=number,
            revision=revision,
            step_sha256=checksum(
                item["plan"].snapshot.payload.steps[number - 1].model_dump(mode="json")
            ),
        )

    def permit(identity=None, node="n", fence=None):
        return item["ledger"].authorize_serial_execution_step(
            node,
            command.command_id,
            grant.fencing_token if fence is None else fence,
            step=identity or step(),
        )

    def confirm(identity, succeeded):
        return item["ledger"].confirm_serial_execution_step(
            "n", command.command_id, grant.fencing_token, step=identity, succeeded=succeeded
        )

    return item | {
        "grant": grant,
        "command": command,
        "step": step,
        "permit": permit,
        "confirm": confirm,
    }


def test_serial_progress_advances_exactly_once_and_failure_aborts_only_its_transaction(progress):
    item = progress
    first = item["step"]()
    assert item["permit"]().pending
    with pytest.raises(LeaseError, match="SERIAL_STEP_ALREADY_AUTHORIZED"):
        item["permit"]()
    next_state = item["confirm"](first, True)
    assert (next_state.row_index, next_state.step_number, next_state.revision) == (0, 2, 1)
    assert item["confirm"](first, True) == next_state
    with pytest.raises(LeaseError, match="SERIAL_STEP_CONFLICT"):
        item["confirm"](first, False)
    second = item["step"](0, 2, 1)
    with pytest.raises(LeaseError, match="SERIAL_STEP_NOT_AUTHORIZED"):
        item["confirm"](second, True)
    next_row = item["confirm"](second, False)
    assert (
        next_row.row_index,
        next_row.step_number,
        next_row.revision,
        next_row.failed_transactions,
    ) == (1, 1, 2, 1)
    for identity in (item["step"](1, 1, 2), item["step"](1, 2, 3)):
        item["permit"](identity)
        final = item["confirm"](identity, True)
    assert final.complete and final.row_index == 2 and final.revision == 4
    assert final.failed_transactions == 1
    assert item["confirm"](first, True) == next_state
    with pytest.raises(LeaseError, match="SERIAL_STEP_CONFLICT"):
        item["permit"](item["step"](1, 2, 3))
    with psycopg.connect(item["dsn"]) as db:
        assert db.execute("SELECT count(*) FROM serial_step_receipts").fetchone() == (4,)
        assert db.execute("SELECT status FROM resource_leases").fetchone() == ("active",)


def test_concurrent_serial_connection_checks_grant_only_one_permit(progress):
    item = progress

    def check(_):
        try:
            item["permit"]()
            return "authorized"
        except LeaseError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(check, range(2)))
    assert sorted(results) == ["SERIAL_STEP_ALREADY_AUTHORIZED", "authorized"]
    with psycopg.connect(item["dsn"]) as db:
        assert db.execute("SELECT count(*) FROM serial_step_receipts").fetchone() == (1,)


def test_concurrent_identical_serial_receipts_return_same_next_state(progress):
    item = progress
    item["permit"]()
    with ThreadPoolExecutor(max_workers=2) as pool:
        states = list(pool.map(lambda _: item["confirm"](item["step"](), True), range(2)))
    assert states[0] == states[1] and states[0].revision == 1
    with psycopg.connect(item["dsn"]) as db:
        assert db.execute("SELECT count(*) FROM serial_step_receipts").fetchone() == (1,)


@pytest.mark.parametrize(
    "mode",
    [
        "row",
        "position",
        "revision",
        "plan",
        "digest",
        "peer",
        "fence",
        "expired",
        "stopped",
        "stop-requested",
        "approval-revoked",
        "role-revoked",
        "identity-disabled",
        "progress-corrupted",
        "progress-missing",
        "pending-receipt-corrupted",
    ],
)
def test_serial_connection_permit_rejects_any_changed_current_boundary(progress, tmp_path, mode):
    item = progress
    identity = item["step"]()
    node, fence = "n", item["grant"].fencing_token
    if mode in ("row", "position", "revision", "plan", "digest"):
        key, value = {
            "row": ("row_index", 1),
            "position": ("step_number", 2),
            "revision": ("revision", 1),
            "plan": ("plan_sha256", "0" * 64),
            "digest": ("step_sha256", "0" * 64),
        }[mode]
        identity = identity.model_copy(update={key: value})
    elif mode == "peer":
        with psycopg.connect(item["dsn"]) as db:
            db.execute("INSERT INTO runner_nodes VALUES ('peer','h',1000,536870912,100,100,100,5)")
        item["ledger"].register_runner(
            RunnerRegistration(node_id="peer", node_name="peer", agent_version="test")
        )
        node = "peer"
    elif mode == "fence":
        fence += 1
    elif mode == "approval-revoked":
        item["membership"].replace_execution_approvals("p1", (item["single"],))
    elif mode == "role-revoked":
        item["membership"].change("p1", "admin", "operator", "operator", None)
    elif mode == "identity-disabled":
        manage_identity(tmp_path / "members.json", "disable", "operator")
    elif mode == "pending-receipt-corrupted":
        item["permit"]()
        with psycopg.connect(item["dsn"]) as db:
            db.execute(
                "UPDATE serial_step_receipts SET "
                "identity=jsonb_set(identity,'{step_number}','2'::jsonb)"
            )
    else:
        with psycopg.connect(item["dsn"]) as db:
            if mode == "expired":
                db.execute("UPDATE resource_leases SET expires_at=now()-interval '1 second'")
            elif mode == "stopped":
                db.execute(
                    "UPDATE resource_leases SET status='stopped',closed_at=clock_timestamp()"
                )
            elif mode == "stop-requested":
                db.execute("UPDATE resource_leases SET stop_requested=true")
            elif mode == "progress-missing":
                db.execute("DELETE FROM serial_command_progress")
            else:
                db.execute(
                    "UPDATE serial_command_progress SET "
                    "progress=jsonb_set(progress,'{row_index}','1'::jsonb)"
                )
    with pytest.raises(LeaseError):
        item["permit"](identity, node=node, fence=fence)
    with psycopg.connect(item["dsn"]) as db:
        assert db.execute(
            "SELECT count(*) FROM serial_step_receipts WHERE succeeded IS NOT NULL"
        ).fetchone() == (0,)


def test_serial_receipt_update_failure_rolls_back_progress_and_preserves_original_permit(progress):
    item = progress
    item["permit"]()
    with psycopg.connect(item["dsn"]) as db:
        db.execute(
            "CREATE FUNCTION reject_progress_update() RETURNS trigger LANGUAGE plpgsql AS $$ "
            "BEGIN RAISE EXCEPTION 'synthetic progress failure'; END $$"
        )
        db.execute(
            "CREATE TRIGGER fail_progress BEFORE UPDATE ON serial_command_progress "
            "FOR EACH ROW EXECUTE FUNCTION reject_progress_update()"
        )
    with pytest.raises(psycopg.Error):
        item["confirm"](item["step"](), True)
    with psycopg.connect(item["dsn"]) as db:
        assert db.execute("SELECT succeeded,progress FROM serial_step_receipts").fetchone() == (
            None,
            None,
        )
        db.execute("DROP TRIGGER fail_progress ON serial_command_progress")
    assert item["confirm"](item["step"](), True).revision == 1


def test_serial_approval_revoke_after_permit_cannot_advance_a_step(progress):
    item = progress
    item["permit"]()
    item["membership"].replace_execution_approvals("p1", (item["single"],))
    with pytest.raises(LeaseError, match="EXECUTION_NOT_APPROVED"):
        item["confirm"](item["step"](), True)
    with psycopg.connect(item["dsn"]) as db:
        assert db.execute("SELECT succeeded FROM serial_step_receipts").fetchone() == (None,)


def test_serial_completed_receipt_corruption_is_not_trusted_as_current_progress(progress):
    item = progress
    item["permit"]()
    item["confirm"](item["step"](), True)
    with psycopg.connect(item["dsn"]) as db:
        db.execute("UPDATE serial_step_receipts SET progress=%s", (Jsonb({}),))
    with pytest.raises(LeaseError, match="EXECUTION_PLAN_INVALID"):
        item["permit"](item["step"](0, 2, 1))


def settings_for(item, tmp_path):
    return runtime.RuntimeSettings.from_environment(
        {
            "PTS_POSTGRES_DSN": item["dsn"],
            "PTS_CLICKHOUSE_DSN": "http://127.0.0.1:18123/default",
            "PTS_PROJECT_MEMBERS_FILE": str(tmp_path / "members.json"),
        }
    )


def test_serial_migration_backfills_only_known_unexecuted_draft_commands(progress, tmp_path):
    item = progress
    settings = settings_for(item, tmp_path)
    with psycopg.connect(item["dsn"]) as db:
        db.execute("DROP TABLE serial_step_receipts")
        db.execute("DROP TABLE serial_command_progress")
    # Isolated fixture schema represents the prior draft, whose old delivery always hid serial.
    migrations.stamp(runtime.migration_config(settings), "0016_serial_step_identities")
    migrations.upgrade(runtime.migration_config(settings), "head")
    context = item["ledger"].recheck_serial_execution_step(
        "n", item["command"].command_id, item["grant"].fencing_token, step=item["step"]()
    )
    assert context.progress.revision == 0 and not context.pending
    assert reservation_tests.counts(item["dsn"]) == (1, 1, 1, 1)
    with psycopg.connect(item["dsn"]) as db:
        assert db.execute("SELECT plan_sha256 FROM dataset_execution_plans").fetchone() == (
            item["approval"].plan_sha256,
        )


@pytest.mark.parametrize("damage", ["table", "column"])
def test_postgres_readiness_probes_new_serial_storage_and_recovers(progress, tmp_path, damage):
    item = progress
    settings = settings_for(item, tmp_path)
    assert runtime.check_postgres(settings) == "ok"
    with psycopg.connect(item["dsn"]) as db:
        if damage == "table":
            db.execute("ALTER TABLE serial_command_progress RENAME TO serial_progress_missing")
        else:
            db.execute("ALTER TABLE serial_step_receipts RENAME COLUMN identity TO broken_identity")
    assert runtime.check_postgres(settings) == "schema_mismatch"
    with psycopg.connect(item["dsn"]) as db:
        if damage == "table":
            db.execute("ALTER TABLE serial_progress_missing RENAME TO serial_command_progress")
        else:
            db.execute("ALTER TABLE serial_step_receipts RENAME COLUMN broken_identity TO identity")
    assert runtime.check_postgres(settings) == "ok"


def test_serial_reservation_rejects_more_than_finite_row_budget_before_allocating(
    serial_reservation,
):
    item = serial_reservation
    with pytest.raises(LeaseError, match="EXECUTION_PLAN_INVALID"):
        reserve_dataset_plan(
            item["data"],
            item["ledger"],
            "operator",
            item["request"],
            key=LeaseKey(project_id="p1", run_id="too-many", shard_id="serial", attempt=1),
            node_id="n",
            resources=Resources(cpu_millicores=100, memory_bytes=67108864),
            ttl_seconds=30,
            rows=21,
        )
    assert reservation_tests.counts(item["dsn"]) == (0, 0, 0, 0)


def test_serial_progress_lock_timeout_leaves_no_permit_and_recovery_is_safe(progress):
    item = progress
    from pts_platform.project_membership import PostgresProjectMembership

    with psycopg.connect(item["dsn"]) as blocker:
        PostgresProjectMembership.lock_project(blocker, "p1")
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(item["permit"])
            with pytest.raises((psycopg.errors.QueryCanceled, psycopg.errors.LockNotAvailable)):
                future.result(timeout=5)
    with psycopg.connect(item["dsn"]) as db:
        assert db.execute("SELECT count(*) FROM serial_step_receipts").fetchone() == (0,)
    assert item["permit"]().pending


def test_serial_full_plan_byte_budget_is_checked_before_reservation(serial_reservation):
    item = serial_reservation
    draft = HttpRequestDraft.model_validate(
        {
            "spec": {
                "project_id": "p1",
                "request_id": "large",
                "method": "POST",
                "path": "/large",
                "body_json": '{"padding":"' + "x" * 4096 + '"}',
            },
            "config": {"base_url": "https://example.test"},
        }
    )
    saved = item["drafts"].save("p1", "large", 1, draft)
    reference = item["drafts"].publish("p1", "large", 1, saved.content_sha256)
    saved_scenario = item["scenarios"].save(
        "p1",
        "large-chain",
        1,
        SerialHttpScenarioDraft.model_validate(
            {"mode": "serial", "steps": [reference.model_dump(mode="json")] * 100}
        ),
    )
    snapshot = item["scenarios"].snapshot("p1", "large-chain", 1, saved_scenario.content_sha256)
    selection = SerialDatasetExecutionSelection(
        dataset=item["plan"].dataset,
        scenario={
            "project_id": "p1",
            "scenario_id": "large-chain",
            "version": 1,
            "content_sha256": saved_scenario.content_sha256,
            "snapshot_digest": snapshot.digest,
        },
    )
    request = SerialDatasetExecutionAdmissionRequest(environment="SIT", plan=selection)
    with pytest.raises(LeaseError, match="EXECUTION_PLAN_INVALID"):
        item["reserve"](request)
    assert reservation_tests.counts(item["dsn"]) == (0, 0, 0, 0)


def test_serial_progress_initialization_failure_cannot_leave_a_deliverable_command(
    serial_reservation,
):
    item = serial_reservation
    item["reserve"]()
    with psycopg.connect(item["dsn"]) as db:
        db.execute(
            "CREATE FUNCTION reject_serial_progress_insert() RETURNS trigger "
            "LANGUAGE plpgsql AS $$ "
            "BEGIN RAISE EXCEPTION 'synthetic initial progress failure'; END $$"
        )
        db.execute(
            "CREATE TRIGGER fail_initial_progress BEFORE INSERT ON serial_command_progress "
            "FOR EACH ROW EXECUTE FUNCTION reject_serial_progress_insert()"
        )
    with pytest.raises(psycopg.Error):
        item["ledger"].deliver_runner_command()
    with psycopg.connect(item["dsn"]) as db:
        assert db.execute("SELECT count(*) FROM runner_commands").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM serial_command_progress").fetchone() == (0,)
        assert db.execute("SELECT completed_at IS NULL FROM outbox_events").fetchone() == (True,)
        db.execute("DROP TRIGGER fail_initial_progress ON serial_command_progress")
        db.execute("UPDATE outbox_events SET available_at=clock_timestamp()")
    assert item["ledger"].deliver_runner_command() == "delivered"
    with psycopg.connect(item["dsn"]) as db:
        assert db.execute("SELECT count(*) FROM serial_command_progress").fetchone() == (1,)


def test_serial_progress_starts_at_actual_nonzero_allocated_transaction_position(
    serial_reservation,
):
    item = serial_reservation
    response = item["api"].put(
        "/api/v1/projects/p1/runs/ordinary-before",
        headers=reservation_tests.bearer(item["tokens"]),
        json=item["body"],
    )
    assert response.status_code == 202
    assert item["ledger"].deliver_runner_command() == "delivered"
    grant = item["reserve"]()
    assert grant.allocation.start_row == 2
    assert item["ledger"].deliver_runner_command() == "delivered"
    (staged,) = item["ledger"].list_staged_serial_commands("n")
    identity = SerialExecutionStep(
        plan_sha256=item["approval"].plan_sha256,
        row_index=2,
        step_number=1,
        revision=0,
        step_sha256=checksum(item["plan"].snapshot.payload.steps[0].model_dump(mode="json")),
    )
    context = item["ledger"].authorize_serial_execution_step(
        "n", staged.command_id, grant.fencing_token, step=identity
    )
    assert context.progress.row_index == 2 and context.pending
    with pytest.raises(LeaseError, match="SERIAL_STEP_CONFLICT"):
        item["ledger"].recheck_serial_execution_step(
            "n",
            staged.command_id,
            grant.fencing_token,
            step=identity.model_copy(update={"row_index": 0}),
        )
