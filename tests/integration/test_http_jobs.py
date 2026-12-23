"""Public job submission uses fixed published assets and atomic formal reservations."""

import json
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from fastapi.testclient import TestClient
from pts_platform.control_plane import app_from_environment
from pts_platform.datasets.models import DatasetDefinition
from pts_platform.datasets.storage import PostgresDatasetVersionStore
from pts_platform.execution_authorization import ExecutionApproval
from pts_platform.http_spec.assets import HttpDraftVersionStore
from pts_platform.leases.plan import PublishedDatasetExecutionPlan
from pts_platform.project_membership import PostgresProjectMembership
from pts_platform.version_storage import PostgresVersionRows, VersionTable
from test_runtime_access import bearer
from test_runtime_access import deployment as deployment


@pytest.fixture
def jobs(deployment, tmp_path):  # noqa: F811 - shared PostgreSQL deployment fixture
    dsn, members, tokens, _ = deployment
    with psycopg.connect(dsn) as db:
        db.execute(
            "INSERT INTO resource_host_budgets VALUES ('h', 1000, 536870912, 100, 100, 100, 5)"
        )
        db.execute("INSERT INTO runner_nodes VALUES ('n', 'h', 1000, 536870912, 100, 100, 100, 5)")
    placements = tmp_path / "placements.json"
    placements.write_text(
        json.dumps(
            [
                {
                    "project_id": "p1",
                    "node_id": "n",
                    "max_rows": 2,
                    "ttl_seconds": 30,
                    "resources": {
                        "cpu_millicores": 100,
                        "memory_bytes": 67108864,
                        "file_descriptors": 10,
                        "connections": 1,
                    },
                }
            ]
        )
    )
    env = {
        "PTS_PROJECT_MEMBERS_FILE": str(members),
        "PTS_DATASET_POSTGRES_DSN": dsn,
        "PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN": dsn,
        "PTS_DURABLE_EXECUTION_APPROVALS": "1",
        "PTS_RUN_PLACEMENTS_FILE": str(placements),
    }
    first, second = TestClient(app_from_environment(env)), TestClient(app_from_environment(env))
    editor = bearer(tokens, "editor")
    draft = first.post(
        "/api/v1/projects/p1/http-request-drafts",
        headers=editor,
        json={"request_id": "r", "source": "https://example.test/orders"},
    ).json()
    version_url = "/api/v1/projects/p1/apis/r/versions/1"
    saved = first.put(version_url, headers=editor, json=draft)
    assert saved.status_code == 200
    reference = first.put(
        version_url + "/publication",
        headers=editor,
        json={"content_sha256": saved.json()["content_sha256"]},
    ).json()
    store = PostgresDatasetVersionStore(dsn)
    data = store.upload(
        "p1",
        DatasetDefinition(
            project_id="p1",
            dataset_id="data",
            version=1,
            format="csv",
            columns=[{"name": "account"}],
        ),
        b"account\na\nb\nc\nd\ne\nf\n",
    )
    drafts = HttpDraftVersionStore(
        PostgresVersionRows(dsn, VersionTable.HTTP_DRAFT),
        PostgresVersionRows(dsn, VersionTable.HTTP_PUBLICATION),
    )
    plan = PublishedDatasetExecutionPlan(
        dataset={"dataset_ref": data.ref},
        snapshot=drafts.snapshot_published("p1", "r", 1, reference["content_sha256"]),
    )
    approved = ExecutionApproval(project_id="p1", **plan.authorization("p1", "SIT").model_dump())
    PostgresProjectMembership(dsn).replace_execution_approvals("p1", (approved,))
    body = {
        "environment": "SIT",
        "plan": {
            "publication": reference,
            "dataset": {"dataset_ref": data.ref.model_dump(mode="json")},
        },
        "rows": 2,
    }
    return dsn, tokens, first, second, body, approved


def counts(dsn):
    with psycopg.connect(dsn) as db:
        return tuple(
            db.execute(
                """SELECT (SELECT count(*) FROM resource_leases),
                    (SELECT count(*) FROM dataset_execution_plans),
                    (SELECT count(*) FROM dataset_allocations),
                    (SELECT count(*) FROM outbox_events)"""
            ).fetchone()
        )


def test_public_published_job_is_atomic_idempotent_and_survives_replica_restart(jobs):
    dsn, tokens, first, second, body, approval = jobs
    path = "/api/v1/projects/p1/runs/job1"
    response = first.put(path, headers=bearer(tokens), json=body)
    assert response.status_code == 202, response.text
    result = response.json()
    assert result["state"] == "reserved" and result["result"] == "pending"
    assert result["plan_sha256"] == approval.plan_sha256
    assert response.headers["cache-control"] == "no-store"
    assert second.put(path, headers=bearer(tokens), json=body).json() == result
    assert second.get(path, headers=bearer(tokens, "editor")).json() == result
    assert counts(dsn) == (1, 1, 1, 1)
    with psycopg.connect(dsn) as db:
        assert db.execute("SELECT start_row, end_row FROM dataset_allocations").fetchone() == (0, 2)
        assert db.execute("SELECT event_type FROM outbox_events").fetchone() == ("formal_reserved",)
        assert db.execute("SELECT node_id, cpu_millicores FROM resource_leases").fetchone() == (
            "n",
            100,
        )


@pytest.mark.parametrize(
    "actor,project,status",
    [("editor", "p1", 403), ("other", "p1", 403), ("operator", "p2", 403), ("missing", "p1", 401)],
)
def test_run_authorization_precedes_request_body(jobs, actor, project, status):
    dsn, tokens, client, _, _, _ = jobs

    def unread():
        pytest.fail("unauthorized body consumed")
        yield b""

    headers = bearer(tokens, actor) if actor != "missing" else {}
    response = client.put(
        f"/api/v1/projects/{project}/runs/denied", headers=headers, content=unread()
    )
    assert response.status_code == status
    assert counts(dsn) == (0, 0, 0, 0)


@pytest.mark.parametrize(
    "change,status",
    [
        ("environment", 403),
        ("cross-project", 403),
        ("row-limit", 422),
        ("node-injection", 422),
        ("raw-snapshot", 422),
        ("changed-rows", 409),
    ],
)
def test_invalid_or_conflicting_job_cannot_reserve_resources(jobs, change, status):
    dsn, tokens, client, _, body, _ = jobs
    if change == "environment":
        body["environment"] = "PRE"
    elif change == "cross-project":
        body["plan"]["publication"]["project_id"] = "p2"
    elif change == "row-limit":
        body["rows"] = 3
    elif change == "node-injection":
        body["node_id"] = "attacker"
    elif change == "raw-snapshot":
        body["plan"] = {"snapshot": {}}
    else:
        assert (
            client.put(
                "/api/v1/projects/p1/runs/one", headers=bearer(tokens), json=body
            ).status_code
            == 202
        )
        body["rows"] = 1
    response = client.put("/api/v1/projects/p1/runs/one", headers=bearer(tokens), json=body)
    assert response.status_code == status, response.text
    assert counts(dsn) == ((1, 1, 1, 1) if change == "changed-rows" else (0, 0, 0, 0))


def test_concurrent_submission_allocates_one_range_and_event(jobs):
    dsn, tokens, first, second, body, _ = jobs

    def submit(client):
        return client.put("/api/v1/projects/p1/runs/concurrent", headers=bearer(tokens), json=body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(submit, (first, second)))
    assert [r.status_code for r in responses] == [202, 202]
    assert responses[0].json() == responses[1].json()
    assert counts(dsn) == (1, 1, 1, 1)


def test_revoked_approval_and_expired_lease_never_report_success(jobs):
    dsn, tokens, first, second, body, _ = jobs
    path = "/api/v1/projects/p1/runs/one"
    assert first.put(path, headers=bearer(tokens), json=body).status_code == 202
    PostgresProjectMembership(dsn).replace_execution_approvals("p1", ())
    assert second.put(path, headers=bearer(tokens), json=body).status_code == 403
    with psycopg.connect(dsn) as db:
        db.execute(
            "UPDATE resource_leases SET expires_at = clock_timestamp() - interval '1 second'"
        )
    result = second.get(path, headers=bearer(tokens)).json()
    assert result["state"] == "expired_unconfirmed" and result["result"] == "pending"
    assert counts(dsn) == (1, 1, 1, 1)


def test_run_query_isolated_and_unknown_run_is_fixed_404(jobs):
    _, tokens, client, _, _, _ = jobs
    assert (
        client.get("/api/v1/projects/p1/runs/missing", headers=bearer(tokens, "other")).status_code
        == 403
    )
    response = client.get("/api/v1/projects/p1/runs/missing", headers=bearer(tokens))
    assert response.status_code == 404
    assert response.json() == {"detail": {"code": "RUN_NOT_FOUND"}}


def test_job_openapi_describes_streamed_request_schema(jobs):
    _, _, client, _, _, _ = jobs
    schema = client.get("/openapi.json").json()
    body = schema["paths"]["/api/v1/projects/{project_id}/runs/{run_id}"]["put"]["requestBody"]
    assert (
        body["content"]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/HttpRunSubmission"
    )
    contract = schema["components"]["schemas"]["HttpRunSubmission"]
    assert set(contract["required"]) == {"environment", "plan"}
    assert contract["additionalProperties"] is False
    assert (
        contract["properties"]["plan"]["$ref"].rsplit("/", 1)[1] in schema["components"]["schemas"]
    )


def test_real_job_schema_damage_changes_readiness(deployment):  # noqa: F811
    from pts_platform.runtime import RuntimeSettings, check_postgres

    dsn = deployment[0]
    settings = RuntimeSettings(postgres_dsn=dsn, clickhouse_dsn="http://127.0.0.1:1/default")
    assert check_postgres(settings) == "ok"
    with psycopg.connect(dsn) as db:
        db.execute("ALTER TABLE resource_leases RENAME TO saved_leases")
    try:
        assert check_postgres(settings) == "schema_mismatch"
    finally:
        with psycopg.connect(dsn) as db:
            db.execute("ALTER TABLE saved_leases RENAME TO resource_leases")
    assert check_postgres(settings) == "ok"
