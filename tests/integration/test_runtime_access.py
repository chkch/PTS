"""Real PostgreSQL approval updates and project-scoped runtime secret resolution."""

import json
import os
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pts_platform.cli import main
from pts_platform.control_plane import app_from_environment
from pts_platform.execution_authorization import ExecutionApproval
from pts_platform.identities import manage_identity
from pts_platform.project_membership import PostgresProjectMembership

pytestmark = pytest.mark.skipif(
    not os.getenv("PTS_TEST_POSTGRES_DSN"), reason="Real PostgreSQL required"
)
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    base = os.getenv("PTS_TEST_POSTGRES_DSN")
    if not base:
        pytest.skip("PTS_TEST_POSTGRES_DSN is required for real runtime access integration")
    name = "access_" + uuid4().hex
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
        try:
            dsn = make_conninfo(base, options=f"-c search_path={name}", application_name=name)
            monkeypatch.setenv("PTS_POSTGRES_DSN", dsn)
            command.upgrade(Config(ROOT / "alembic.ini"), "head")
            members = tmp_path / "members.json"
            tokens = {
                member: manage_identity(members, "create", member, roles=roles)["token"]
                for member, roles in (
                    ("admin", {"p1": "admin"}),
                    ("other", {"p2": "admin"}),
                    ("operator", {"p1": "operator"}),
                    ("editor", {"p1": "editor"}),
                )
            }
            env = {
                "PTS_PROJECT_MEMBERS_FILE": str(members),
                "PTS_DATASET_POSTGRES_DSN": dsn,
                "PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN": dsn,
                "PTS_DURABLE_EXECUTION_APPROVALS": "1",
            }
            clients = (TestClient(app_from_environment(env)), TestClient(app_from_environment(env)))
            yield dsn, members, tokens, clients
        finally:
            # A gRPC transport can finish before its handler returns from a final DB read.
            # Wait for this fixture's sessions to close before taking DDL locks.
            deadline = monotonic() + 5
            while admin.execute(
                "SELECT 1 FROM pg_stat_activity WHERE application_name = %s LIMIT 1", (name,)
            ).fetchone():
                if monotonic() >= deadline:
                    pytest.fail("Owned test database sessions did not drain before schema cleanup")
                sleep(0.02)
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))


def bearer(tokens, actor="operator"):
    return {"Authorization": "Bearer " + tokens[actor]}


AUTH = {"environment": "SIT", "plan_sha256": "a" * 64, "target_origins": ["https://example.test"]}


def test_live_approval_and_revoke_are_shared_by_replicas(deployment, tmp_path, capsys):
    dsn, _, tokens, (first, second) = deployment
    inventory = tmp_path / "approvals.json"
    inventory.write_text(json.dumps([{"project_id": "p1", **AUTH}]))
    url = "/api/v1/projects/p1/execution-authorization"
    assert first.post(url, headers=bearer(tokens), json=AUTH).status_code == 403
    assert main(["approvals", "p1", str(inventory)]) == 0
    assert capsys.readouterr().out == '{"project_id": "p1", "approval_count": 1}\n'
    assert second.post(url, headers=bearer(tokens), json=AUTH).status_code == 204
    listed = first.get(
        "/api/v1/projects/p1/environments/SIT/execution-approvals", headers=bearer(tokens, "admin")
    )
    assert listed.json()["items"] == [{"project_id": "p1", **AUTH}]
    assert listed.headers["cache-control"] == "no-store"
    inventory.write_text("[]")
    assert main(["approvals", "p1", str(inventory)]) == 0
    assert second.post(url, headers=bearer(tokens), json=AUTH).status_code == 403
    with psycopg.connect(dsn) as db:
        assert [
            r[0]
            for r in db.execute("SELECT decision FROM project_execution_audit ORDER BY event_id")
        ] == ["execution_not_approved", "authorized", "execution_not_approved"]


@pytest.mark.parametrize(
    "actor,status", [("admin", 200), ("other", 403), ("operator", 403), ("editor", 403)]
)
def test_environment_configuration_is_project_admin_only(deployment, actor, status):
    _, _, tokens, (client, _) = deployment
    assert (
        client.get("/api/v1/projects/p1/environments", headers=bearer(tokens, actor)).status_code
        == status
    )
    assert (
        client.get(
            "/api/v1/projects/p1/environments/SIT/execution-approvals",
            headers=bearer(tokens, actor),
        ).status_code
        == status
    )


@pytest.mark.parametrize(
    "damage", ["cross-project", "duplicate", "PRO", "duplicate-key", "too-large"]
)
def test_bad_inventory_does_not_clear_existing_approval(deployment, tmp_path, capsys, damage):
    dsn, _, _, _ = deployment
    membership = PostgresProjectMembership(dsn)
    approved = ExecutionApproval(project_id="p1", **AUTH)
    membership.replace_execution_approvals("p1", (approved,))
    row = approved.model_dump(mode="json")
    raw = json.dumps([row])
    if damage == "cross-project":
        raw = json.dumps([{**row, "project_id": "p2"}])
    elif damage == "duplicate":
        raw = json.dumps([row, row])
    elif damage == "PRO":
        raw = json.dumps([{**row, "environment": "PRO"}])
    elif damage == "duplicate-key":
        raw = '[{"project_id":"p1","project_id":"p2"}]'
    else:
        raw = " " * (1024 * 1024 + 1)
    path = tmp_path / "bad.json"
    path.write_text(raw)
    assert main(["approvals", "p1", str(path)]) == 2
    assert (
        capsys.readouterr().out == '{"status": "error", "code": "APPROVAL_CONFIGURATION_FAILED"}\n'
    )
    assert membership.approvals("p1", "SIT")["items"] == [row]


def test_approval_pagination_and_environment_isolation(deployment):
    dsn, _, tokens, (client, _) = deployment
    inventory = tuple(
        ExecutionApproval(project_id="p1", **(AUTH | {"plan_sha256": f"{i:064x}"}))
        for i in range(101)
    )
    PostgresProjectMembership(dsn).replace_execution_approvals("p1", inventory)
    url = "/api/v1/projects/p1/environments/SIT/execution-approvals"
    page = client.get(url, headers=bearer(tokens, "admin")).json()
    assert len(page["items"]) == 100
    following = client.get(
        url, params={"after": page["next_after"]}, headers=bearer(tokens, "admin")
    ).json()
    assert len(following["items"]) == 1 and following["next_after"] is None
    assert (
        client.get(url.replace("/SIT/", "/PRE/"), headers=bearer(tokens, "admin")).json()["items"]
        == []
    )
    assert (
        client.get(url.replace("/SIT/", "/PRO/"), headers=bearer(tokens, "admin")).status_code
        == 422
    )


def secret_plan():
    from pts_platform.http_spec.models import HttpConfig, HttpRequestSpec, Layer, SecretRef
    from pts_platform.http_spec.resolver import resolve_http
    from pts_platform.leases.plan import DatasetExecutionPlan

    ref = SecretRef(secret_id="api-key", version=2)
    snapshot = resolve_http(
        HttpRequestSpec(project_id="p1", request_id="r", path="/orders"),
        (
            Layer(
                scope="api",
                config=HttpConfig(
                    base_url="https://example.test", headers=({"name": "x-api-key", "value": ref},)
                ),
            ),
        ),
    )
    return DatasetExecutionPlan(
        snapshot=snapshot,
        dataset={
            "dataset_ref": {
                "project_id": "p1",
                "dataset_id": "data",
                "version": 1,
                "content_sha256": "b" * 64,
                "schema_sha256": "c" * 64,
            }
        },
    ), ref


def secret_provider(deployment, tmp_path):
    from pts_platform.secrets import ProjectSecretProvider

    dsn, members, _, _ = deployment
    plan, ref = secret_plan()
    path = tmp_path / "secrets.json"
    path.write_text(
        json.dumps(
            [
                {
                    "project_id": "p1",
                    "environment": "SIT",
                    "ref": ref.model_dump(),
                    "value": "runtime-only-private-key",
                }
            ]
        )
    )
    path.chmod(0o600)
    membership = PostgresProjectMembership(dsn)
    membership.replace_execution_approvals(
        "p1", (ExecutionApproval(project_id="p1", **plan.authorization("p1", "SIT").model_dump()),)
    )
    provider = ProjectSecretProvider(path, members, membership)
    return provider, path, membership, plan, ref


def test_approved_secret_resolution_renders_only_transient_request(deployment, tmp_path):
    from pts_platform.http_spec.runtime import prepare_request

    provider, _, _, plan, ref = secret_provider(deployment, tmp_path)
    resolver = provider.bind("operator", plan, "SIT")
    result = prepare_request(plan.snapshot, {}, secret_resolver=resolver)
    assert dict(result.headers)["x-api-key"] == "runtime-only-private-key"
    assert "runtime-only-private-key" not in repr(result) + repr(provider) + plan.model_dump_json()
    assert (
        "runtime-only-private-key"
        not in deployment[3][0]
        .get("/api/v1/projects/p1/execution-audit-logs", headers=bearer(deployment[2], "admin"))
        .text
    )


@pytest.mark.parametrize(
    "revocation", ["approval", "disabled", "expired", "role", "catalog-missing", "db-unavailable"]
)
def test_secret_resolver_rechecks_permission_on_each_preparation(deployment, tmp_path, revocation):
    from datetime import UTC, datetime, timedelta

    from pts_platform.http_spec.runtime import prepare_request

    provider, _, membership, plan, _ = secret_provider(deployment, tmp_path)
    resolver = provider.bind("operator", plan, "SIT")
    prepare_request(plan.snapshot, {}, secret_resolver=resolver)
    if revocation == "approval":
        membership.replace_execution_approvals("p1", ())
    elif revocation == "disabled":
        manage_identity(deployment[1], "disable", "operator")
    elif revocation == "expired":
        catalog = json.loads(deployment[1].read_text())
        for member in catalog:
            if member["member_id"] == "operator":
                member["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        deployment[1].write_text(json.dumps(catalog))
    elif revocation == "role":
        membership.change("p1", "admin", "operator", "operator", None)
    elif revocation == "catalog-missing":
        deployment[1].unlink()
    else:
        membership._dsn = "postgresql://127.0.0.1:1/absent?connect_timeout=1"
    with pytest.raises(ValueError, match="^SECRET_ACCESS_DENIED$"):
        prepare_request(plan.snapshot, {}, secret_resolver=resolver)


@pytest.mark.parametrize("mismatch", ["project", "version", "ref", "environment", "plan", "member"])
def test_secret_plan_project_environment_version_and_identity_are_exact(
    deployment, tmp_path, mismatch
):
    from pts_platform.http_spec.models import SecretRef
    from pts_platform.secrets import SecretAccessDenied

    provider, _, _, plan, ref = secret_provider(deployment, tmp_path)
    environment = "PRE" if mismatch == "environment" else "SIT"
    actor = "editor" if mismatch == "member" else "operator"
    if mismatch == "plan":
        plan = plan.model_copy(
            update={
                "dataset": plan.dataset.model_copy(
                    update={
                        "dataset_ref": plan.dataset.dataset_ref.model_copy(update={"version": 2})
                    }
                )
            }
        )
    resolver = provider.bind(actor, plan, environment)
    project = "p2" if mismatch == "project" else "p1"
    if mismatch == "version":
        ref = SecretRef(secret_id="api-key", version=3)
    if mismatch == "ref":
        ref = SecretRef(secret_id="other", version=2)
    with pytest.raises(SecretAccessDenied, match="^SECRET_ACCESS_DENIED$"):
        resolver(project, ref)


def test_secret_file_revoke_is_live_and_new_values_are_not_cached_between_requests(
    deployment, tmp_path
):
    from pts_platform.http_spec.runtime import prepare_request

    provider, path, _, plan, _ = secret_provider(deployment, tmp_path)
    resolver = provider.bind("operator", plan, "SIT")
    assert dict(prepare_request(plan.snapshot, {}, secret_resolver=resolver).headers)["x-api-key"]
    path.write_text("[]")
    with pytest.raises(ValueError, match="^SECRET_ACCESS_DENIED$"):
        prepare_request(plan.snapshot, {}, secret_resolver=resolver)


def test_projects_list_reflects_durable_grant_and_revoke(deployment):
    dsn, _, tokens, (first, second) = deployment
    headers = bearer(tokens, "editor")
    assert first.get("/api/v1/projects", headers=headers).json()["items"] == [
        {"project_id": "p1", "role": "editor"}
    ]
    membership = PostgresProjectMembership(dsn)
    membership.change("p2", "other", "editor", None, "viewer")
    membership.change("p1", "admin", "editor", "editor", None)
    response = second.get("/api/v1/projects", headers=headers)
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["items"] == [{"project_id": "p2", "role": "viewer"}]
    assert second.get("/api/v1/projects", headers=bearer(tokens, "admin")).json()["items"] == [
        {"project_id": "p1", "role": "admin"}
    ]
