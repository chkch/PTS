"""Server-rebuilt complete serial plans reserve atomically without old delivery."""

from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
import test_http_jobs as job_tests
import test_runtime_access as access_tests
from pts_platform.datasets.storage import PostgresDatasetVersionStore
from pts_platform.execution_authorization import ExecutionApproval
from pts_platform.http_spec.assets import HttpDraftVersionStore
from pts_platform.http_spec.models import checksum
from pts_platform.http_spec.scenarios import HttpScenarioDraftVersionStore, SerialHttpScenarioDraft
from pts_platform.leases import LeaseKey, PostgresLeaseStore, Resources, RunnerRegistration
from pts_platform.leases.models import LeaseError
from pts_platform.leases.plan import (
    SerialDatasetExecutionAdmissionRequest,
    SerialDatasetExecutionPlan,
    SerialDatasetExecutionSelection,
)
from pts_platform.project_membership import PostgresProjectMembership, execution_member_roles
from pts_platform.scheduler import reserve_dataset_plan
from pts_platform.version_storage import PostgresVersionRows, VersionTable
from test_runtime_access import bearer

jobs = job_tests.jobs
deployment = access_tests.deployment


def counts(dsn):
    with psycopg.connect(dsn) as db:
        return db.execute(
            "SELECT (SELECT count(*) FROM resource_leases),"
            "(SELECT count(*) FROM dataset_allocations),"
            "(SELECT count(*) FROM dataset_execution_plans),"
            "(SELECT count(*) FROM outbox_events)"
        ).fetchone()


@pytest.fixture
def serial_reservation(jobs, tmp_path):
    dsn, tokens, api, _, body, single_approval = jobs
    drafts = HttpDraftVersionStore(
        PostgresVersionRows(dsn, VersionTable.HTTP_DRAFT),
        PostgresVersionRows(dsn, VersionTable.HTTP_PUBLICATION),
    )
    scenarios = HttpScenarioDraftVersionStore(
        PostgresVersionRows(dsn, VersionTable.HTTP_SCENARIO_DRAFT), drafts
    )
    publication = body["plan"]["publication"]
    saved = scenarios.save(
        "p1",
        "chain",
        1,
        SerialHttpScenarioDraft.model_validate(
            {
                "mode": "serial",
                "steps": [publication, publication],
            }
        ),
    )
    snapshot = scenarios.snapshot("p1", "chain", 1, saved.content_sha256)
    plan = SerialDatasetExecutionPlan(snapshot=snapshot, dataset=body["plan"]["dataset"])
    request = SerialDatasetExecutionAdmissionRequest(
        environment="SIT",
        plan=SerialDatasetExecutionSelection(scenario=plan.reference(), dataset=plan.dataset),
    )
    approval = ExecutionApproval(project_id="p1", **plan.authorization("p1", "SIT").model_dump())
    membership = PostgresProjectMembership(dsn)
    membership.replace_execution_approvals("p1", (single_approval, approval))
    members = tmp_path / "members.json"

    def ledger():
        return PostgresLeaseStore(
            dsn, execution_members=lambda: execution_member_roles(str(members))
        )

    store = ledger()
    store.register_runner(RunnerRegistration(node_id="n", node_name="n", agent_version="test"))
    data = PostgresDatasetVersionStore(dsn)

    def reserve(submission=request):
        return reserve_dataset_plan(
            data,
            ledger(),
            "operator",
            submission,
            key=LeaseKey(project_id="p1", run_id="serial-reserve", shard_id="serial", attempt=1),
            node_id="n",
            resources=Resources(
                cpu_millicores=100, memory_bytes=67108864, file_descriptors=10, connections=1
            ),
            ttl_seconds=30,
            rows=2,
        ).lease

    return {
        "dsn": dsn,
        "drafts": drafts,
        "scenarios": scenarios,
        "tokens": tokens,
        "api": api,
        "body": body,
        "plan": plan,
        "request": request,
        "approval": approval,
        "single": single_approval,
        "membership": membership,
        "ledger": store,
        "data": data,
        "reserve": reserve,
    }


def test_serial_reservation_is_atomic_idempotent_and_hidden_from_old_commands(serial_reservation):
    item = serial_reservation
    grant = item["reserve"]()
    assert item["reserve"]() == grant
    assert counts(item["dsn"]) == (1, 1, 1, 1)
    with psycopg.connect(item["dsn"]) as db:
        stored = db.execute(
            "SELECT actor_member_id,plan_sha256,plan FROM dataset_execution_plans"
        ).fetchone()
        assert stored == (
            "operator",
            item["approval"].plan_sha256,
            item["plan"].model_dump(mode="json"),
        )
        assert db.execute("SELECT start_row,end_row FROM dataset_allocations").fetchone() == (0, 2)
    ledger = item["ledger"]
    assert ledger.deliver_runner_command() == "delivered"
    assert ledger.list_runner_commands("n") == ()
    assert ledger.list_staged_plan_commands("n", include_published=True) == ()
    assert ledger.next_published_snapshot_delivery("n") is None
    (staged,) = ledger.list_staged_serial_commands("n")
    assert staged.submission.plan == item["plan"]
    assert staged.lease.fencing_token == grant.fencing_token
    for method, extra in (
        (ledger.recheck_staged_plan_command, {"allow_published": True}),
        (ledger.recheck_staged_serial_step, {"step_number": 1, "step_sha256": "a" * 64}),
    ):
        with pytest.raises(LeaseError, match="RUNNER_COMMAND_NOT_FOUND"):
            method(
                "n",
                staged.command_id,
                grant.fencing_token,
                plan_sha256=item["approval"].plan_sha256,
                **extra,
            )


def test_old_published_delivery_remains_available_alongside_hidden_serial_command(
    serial_reservation,
):
    item = serial_reservation
    item["reserve"]()
    assert item["ledger"].deliver_runner_command() == "delivered"
    response = item["api"].put(
        "/api/v1/projects/p1/runs/ordinary", headers=bearer(item["tokens"]), json=item["body"]
    )
    assert response.status_code == 202, response.text
    assert item["ledger"].deliver_runner_command() == "delivered"
    ordinary = item["ledger"].next_published_snapshot_delivery("n")
    assert ordinary is not None and ordinary.lease.key.run_id == "ordinary"
    (serial,) = item["ledger"].list_staged_serial_commands("n")
    assert serial.lease.key.run_id == "serial-reserve"


@pytest.mark.parametrize(
    "mode",
    [
        "snapshot-digest",
        "content-digest",
        "missing-version",
        "snapshot-only-approval",
        "single-only-approval",
        "wrong-origin",
        "role-revoked-between-metadata-and-lock",
    ],
)
def test_serial_reservation_rebuilds_fixed_source_and_checks_current_full_approval(
    serial_reservation, monkeypatch, mode
):
    item = serial_reservation
    data = item["request"].model_dump(mode="json")
    if mode == "snapshot-digest":
        data["plan"]["scenario"]["snapshot_digest"] = "0" * 64
    elif mode == "content-digest":
        data["plan"]["scenario"]["content_sha256"] = "0" * 64
    elif mode == "missing-version":
        data["plan"]["scenario"]["version"] = 2
    elif mode == "snapshot-only-approval":
        approval = item["approval"].model_copy(
            update={"plan_sha256": checksum(item["plan"].snapshot.model_dump(mode="json"))}
        )
        item["membership"].replace_execution_approvals("p1", (approval,))
    elif mode == "single-only-approval":
        item["membership"].replace_execution_approvals("p1", (item["single"],))
    elif mode == "wrong-origin":
        approval = item["approval"].model_copy(update={"target_origins": ("https://other.test",)})
        item["membership"].replace_execution_approvals("p1", (approval,))
    else:
        read = item["data"].read

        def revoke(*args):
            metadata = read(*args)
            item["membership"].change("p1", "admin", "operator", "operator", None)
            return metadata

        monkeypatch.setattr(item["data"], "read", revoke)
    request = SerialDatasetExecutionAdmissionRequest.model_validate(data)
    with pytest.raises(LeaseError):
        item["reserve"](request)
    assert counts(item["dsn"]) == (0, 0, 0, 0)


def test_serial_concurrent_exact_requests_create_one_fence_and_row_range(serial_reservation):
    item = serial_reservation
    with ThreadPoolExecutor(max_workers=2) as pool:
        grants = list(pool.map(lambda _: item["reserve"](), range(2)))
    assert grants[0] == grants[1] and counts(item["dsn"]) == (1, 1, 1, 1)


def test_serial_outbox_failure_rolls_back_plan_resources_and_rows(serial_reservation):
    item = serial_reservation
    with psycopg.connect(item["dsn"]) as db:
        db.execute(
            "CREATE FUNCTION reject_serial_outbox() RETURNS trigger LANGUAGE plpgsql AS $$ "
            "BEGIN RAISE EXCEPTION 'synthetic outbox failure'; END $$"
        )
        db.execute(
            "CREATE TRIGGER fail_serial BEFORE INSERT ON outbox_events "
            "FOR EACH ROW EXECUTE FUNCTION reject_serial_outbox()"
        )
    with pytest.raises(psycopg.Error):
        item["reserve"]()
    assert counts(item["dsn"]) == (0, 0, 0, 0)


def test_serial_exact_retry_rejects_corrupted_stored_full_plan(serial_reservation):
    item = serial_reservation
    item["reserve"]()
    with psycopg.connect(item["dsn"]) as db:
        db.execute(
            "UPDATE dataset_execution_plans SET plan = jsonb_set(plan,'{kind}',%s::jsonb)",
            ('"altered"',),
        )
    with pytest.raises(LeaseError, match="EXECUTION_PLAN_INVALID"):
        item["reserve"]()
    assert counts(item["dsn"]) == (1, 1, 1, 1)


def test_existing_public_single_job_does_not_accept_serial_selection(serial_reservation):
    item = serial_reservation
    response = item["api"].put(
        "/api/v1/projects/p1/runs/unsupported-serial",
        headers=bearer(item["tokens"]),
        json=item["request"].model_dump(mode="json") | {"rows": 2},
    )
    assert response.status_code == 422
    assert counts(item["dsn"]) == (0, 0, 0, 0)


@pytest.mark.parametrize(
    "mode,decision",
    [
        ("approval-revoked", "execution_not_approved"),
        ("role-revoked", "permission_denied"),
        ("plan-corrupted", "execution_plan_invalid"),
    ],
)
def test_serial_staging_rechecks_current_full_plan_before_creating_command(
    serial_reservation, mode, decision
):
    item = serial_reservation
    grant = item["reserve"]()
    if mode == "approval-revoked":
        item["membership"].replace_execution_approvals("p1", (item["single"],))
    elif mode == "role-revoked":
        item["membership"].change("p1", "admin", "operator", "operator", None)
    else:
        with psycopg.connect(item["dsn"]) as db:
            db.execute(
                "UPDATE dataset_execution_plans SET plan = jsonb_set(plan,'{kind}',%s::jsonb)",
                ('"altered"',),
            )
    assert item["ledger"].deliver_runner_command() == "discarded"
    with psycopg.connect(item["dsn"]) as db:
        assert db.execute("SELECT count(*) FROM runner_commands").fetchone() == (0,)
        assert db.execute("SELECT outcome FROM outbox_events").fetchone() == ("discarded",)
    audit = item["membership"].execution_audit("p1", 0).items[-1]
    assert (audit.phase, audit.decision, audit.fencing_token) == (
        "staging",
        decision,
        grant.fencing_token,
    )
