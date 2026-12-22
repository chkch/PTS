"""Control-plane replica contracts backed by real PostgreSQL."""

import asyncio
import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb
from pts_platform.control_plane import app_from_environment
from pts_platform.datasets.allocation import plan_unique
from pts_platform.datasets.execution import DatasetExecutionConfig
from pts_platform.datasets.models import DatasetDefinition, ShardDemand
from pts_platform.datasets.parser import DatasetError
from pts_platform.datasets.storage import PostgresDatasetVersionStore
from pts_platform.execution_authorization import ExecutionApproval
from pts_platform.http_spec.assets import HttpDraftVersionStore
from pts_platform.http_spec.draft import HttpRequestDraft
from pts_platform.http_spec.models import Header, HttpConfig, HttpRequestSpec, Layer, checksum
from pts_platform.http_spec.resolver import resolve_http
from pts_platform.http_spec.scenarios import (
    HttpScenarioDraftVersionStore,
    SerialHttpScenarioDraft,
    serial_execution_authorization,
)
from pts_platform.leases import (
    AccountDemand,
    LeaseError,
    LeaseKey,
    PostgresLeaseStore,
    Resources,
    RunnerRegistration,
)
from pts_platform.leases.plan import DatasetExecutionAdmission, DatasetExecutionAdmissionRequest
from pts_platform.project_membership import MemberCatalogUnavailable, PostgresProjectMembership
from pts_platform.scheduler import RunnerDatasetInput, prepare_dataset_shard, reserve_dataset_plan
from pts_platform.version_storage import PostgresVersionRows, VersionTable
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "/api/v1/projects/p1"
UPLOAD = f"{PROJECT}/datasets/orders/versions"
CONFIG = f"{PROJECT}/dataset-execution-config"
TOKEN = "A" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}
OPERATOR_TOKEN = "B" * 43
OPERATOR_AUTH = {"Authorization": f"Bearer {OPERATOR_TOKEN}"}
CSV = {
    **AUTH,
    "Content-Type": "text/csv",
    "X-Dataset-Columns": '[{"name":"account"}]',
}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def dataset_dsn(monkeypatch, tmp_path):
    base = os.getenv("PTS_TEST_POSTGRES_DSN")
    if not base:
        pytest.skip("PTS_TEST_POSTGRES_DSN is required for real PostgreSQL integration")
    schema_name = f"datasets_{uuid4().hex}"
    schema = sql.Identifier(schema_name)
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        try:
            dsn = make_conninfo(base, options=f"-c search_path={schema_name}")
            monkeypatch.setenv("PTS_POSTGRES_DSN", dsn)
            command.upgrade(Config(ROOT / "alembic.ini"), "head")
            grants = tmp_path / "writers.json"
            grants.write_text(
                json.dumps(
                    [
                        {
                            "token_sha256": hashlib.sha256(TOKEN.encode()).hexdigest(),
                            "projects": ["p1"],
                        }
                    ]
                )
            )
            monkeypatch.setenv("PTS_PROJECT_WRITERS_FILE", str(grants))
            members = tmp_path / "members.json"
            members.write_text(
                json.dumps(
                    [
                        {
                            "member_id": "qa",
                            "token_sha256": hashlib.sha256(OPERATOR_TOKEN.encode()).hexdigest(),
                            "project_roles": {"p1": "operator"},
                        }
                    ]
                )
            )
            monkeypatch.setenv("PTS_PROJECT_MEMBERS_FILE", str(members))
            monkeypatch.setenv("PTS_DATASET_POSTGRES_DSN", dsn)
            monkeypatch.delenv("PTS_DATASET_DB", raising=False)
            yield dsn
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


@pytest.fixture
async def replicas(dataset_dsn):
    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_from_environment()), base_url="http://first"
        ) as first,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_from_environment()), base_url="http://second"
        ) as second,
    ):
        yield first, second


@pytest.mark.anyio
async def test_replica_reads_and_retries_exact_versions(replicas, dataset_dsn):
    first, second = replicas
    version = 10**30
    url = f"{UPLOAD}/{version}"
    content = b"account\noriginal\n"
    uploaded = await first.put(url, headers=CSV, content=content)
    assert uploaded.status_code == 200
    retried = await second.put(url, headers=CSV, content=content)
    assert retried.status_code == 200
    assert retried.json() == uploaded.json()
    newer = await second.put(f"{UPLOAD}/{version + 1}", headers=CSV, content=b"account\nnew\n")
    assert newer.status_code == 200

    payload = {"dataset_ref": uploaded.json()["ref"]}
    denied = await second.put(url, headers={**CSV, **OPERATOR_AUTH}, content=content)
    assert denied.status_code == 403
    prepared = await second.post(CONFIG, headers=OPERATOR_AUTH, json=payload)
    assert prepared.status_code == 200
    assert prepared.json()["dataset_ref"] == payload["dataset_ref"]
    assert "original" not in prepared.text
    store = PostgresDatasetVersionStore(dataset_dsn)
    metadata = store.metadata("p1", "orders", version)
    allocation = plan_unique(metadata, "p1", "r", (ShardDemand(shard_id="s", row_count=1),))
    config = DatasetExecutionConfig.model_validate_json(prepared.content)
    row = config.open_reader(store, "p1", allocation.allocations[0]).next_row()
    assert row.row_index == 0
    assert row.as_variables() == {"account": "original"}

    foreign = await second.post(
        CONFIG, headers=AUTH, json={"dataset_ref": {**payload["dataset_ref"], "project_id": "p2"}}
    )
    assert foreign.status_code == 403
    with psycopg.connect(dataset_dsn) as db:
        db.execute("UPDATE parameter_dataset_versions SET content = %s", (b"account\nbroken\n",))
    corrupted = await second.post(CONFIG, headers=AUTH, json=payload)
    assert corrupted.status_code == 500
    assert corrupted.json() == {"detail": {"code": "DATASET_VERSION_CORRUPT"}}


@pytest.mark.anyio
@pytest.mark.parametrize("same_content", [True, False])
async def test_concurrent_replica_uploads(replicas, same_content):
    first, second = replicas
    url = f"{UPLOAD}/1"
    initial = b"account\na\n"
    competing = initial if same_content else b"account\nb\n"
    responses = await asyncio.gather(
        first.put(url, headers=CSV, content=initial),
        second.put(url, headers=CSV, content=competing),
    )
    assert sorted(response.status_code for response in responses) == (
        [200, 200] if same_content else [200, 409]
    )
    winner = next(index for index, response in enumerate(responses) if response.status_code == 200)
    retry = await replicas[1 - winner].put(url, headers=CSV, content=(initial, competing)[winner])
    assert retry.status_code == 200
    assert retry.json() == responses[winner].json()
    if not same_content:
        assert responses[1 - winner].json() == {"detail": {"code": "DATASET_VERSION_CONFLICT"}}


@pytest.fixture
def scheduler_db(dataset_dsn):
    with psycopg.connect(dataset_dsn) as db:
        db.execute("INSERT INTO resource_host_budgets VALUES ('h', 10, 10, 10, 10, 10, 2)")
        db.execute("INSERT INTO runner_nodes VALUES ('n', 'h', 10, 10, 10, 10, 10, 2)")
    return dataset_dsn


def prepare_shard(dsn, config, shard="s1", *, project="p1", authorized="p1", accounts=None):
    return prepare_dataset_shard(
        PostgresDatasetVersionStore(dsn),
        PostgresLeaseStore(dsn),
        authorized,
        config,
        key=LeaseKey(project_id=project, run_id="r", shard_id=shard, attempt=1),
        node_id="n",
        resources=Resources(cpu_millicores=1, memory_bytes=1),
        ttl_seconds=30,
        rows=2,
        accounts=accounts,
    )


@pytest.mark.anyio
async def test_authorized_config_reserves_pinned_rows_across_replicas(replicas, scheduler_db):
    first, second = replicas
    original = ["old-alpha", "old-bravo", "old-charlie", "old-delta"]
    result = await first.put(
        f"{UPLOAD}/1", headers=CSV, content=("account\n" + "\n".join(original) + "\n").encode()
    )
    assert result.status_code == 200
    payload = {
        "dataset_ref": result.json()["ref"],
        "read_policy": {"order": "random", "seed": 1},
    }
    denied = await second.post(CONFIG.replace("/p1/", "/p2/"), headers=OPERATOR_AUTH, json=payload)
    assert denied.status_code == 403
    prepared = await second.post(CONFIG, headers=OPERATOR_AUTH, json=payload)
    assert prepared.status_code == 200
    newer = await first.put(f"{UPLOAD}/2", headers=CSV, content=b"account\nnew\n")
    assert newer.status_code == 200
    config = DatasetExecutionConfig.model_validate_json(prepared.content)

    inputs = await asyncio.gather(
        *(asyncio.to_thread(prepare_shard, scheduler_db, config, shard) for shard in ("s1", "s2"))
    )
    assert len({item.lease.fencing_token for item in inputs}) == 2
    assert sorted(
        (item.lease.allocation.start_row, item.lease.allocation.end_row) for item in inputs
    ) == [(0, 2), (2, 4)]
    store = PostgresDatasetVersionStore(scheduler_db)
    restarted = PostgresLeaseStore(scheduler_db)
    restarted.register_runner(RunnerRegistration(node_id="n", node_name="n", agent_version="1"))
    assert restarted.deliver_runner_command() == restarted.deliver_runner_command() == "delivered"
    commands = {
        command.lease.fencing_token: command for command in restarted.list_runner_commands("n")
    }
    for item in inputs:
        serialized = item.model_dump_json()
        assert all(value not in serialized for value in original)
        received = RunnerDatasetInput.model_validate_json(serialized)
        assert received.read_policy == config.read_policy
        with pytest.raises(LeaseError, match="RUNNER_LEASE_MISMATCH"):
            received.open_reader(store, "another-node")
        command = commands[item.lease.fencing_token]
        durable_input = command.dataset_input
        assert durable_input.allocation == received.lease.allocation
        assert durable_input.read_policy == received.read_policy
        assert all(value not in command.model_dump_json() for value in original)
        durable_config = DatasetExecutionConfig(
            dataset_ref=durable_input.allocation.dataset_ref, read_policy=durable_input.read_policy
        )
        reader = durable_config.open_reader(
            store, command.lease.key.project_id, durable_input.allocation
        )
        rows = [reader.next_row(), reader.next_row()]
        assert [row.row_index for row in rows] == [
            item.lease.allocation.end_row - 1,
            item.lease.allocation.start_row,
        ]
        assert all(row.as_variables() == {"account": original[row.row_index]} for row in rows)
        with pytest.raises(DatasetError, match="DATASET_EXHAUSTED"):
            reader.next_row()

    assert prepare_shard(scheduler_db, config) == inputs[0]
    assert await asyncio.gather(
        *(asyncio.to_thread(prepare_shard, scheduler_db, config) for _ in range(2))
    ) == [inputs[0], inputs[0]]
    for changed in (
        DatasetExecutionConfig(dataset_ref=config.dataset_ref),
        DatasetExecutionConfig.model_validate({"dataset_ref": newer.json()["ref"]}),
    ):
        with pytest.raises(LeaseError, match="RESERVATION_CONFLICT"):
            prepare_shard(scheduler_db, changed)
    with pytest.raises(LeaseError, match="DATASET_EXHAUSTED"):
        prepare_shard(scheduler_db, config, "s3")

    lease = inputs[0].lease
    with psycopg.connect(scheduler_db) as db:
        db.execute(
            "UPDATE resource_leases SET expires_at = clock_timestamp() WHERE fencing_token = %s",
            (lease.fencing_token,),
        )
    with pytest.raises(LeaseError, match="LEASE_EXPIRED"):
        prepare_shard(scheduler_db, config)
    lease = inputs[1].lease
    PostgresLeaseStore(scheduler_db).confirm_stopped(lease.key, lease.fencing_token)
    with pytest.raises(LeaseError, match="LEASE_EXPIRED"):
        prepare_shard(scheduler_db, config, "s2")


@pytest.mark.anyio
async def test_preparation_validates_store_and_rolls_back_failed_reservation(
    replicas, scheduler_db
):
    first, _ = replicas
    uploaded = await first.put(f"{UPLOAD}/1", headers=CSV, content=b"account\nfirst\nsecond\n")
    assert uploaded.status_code == 200
    ref = uploaded.json()["ref"]
    config = DatasetExecutionConfig.model_validate({"dataset_ref": ref})
    for project, authorized in [("p2", "p1"), ("p2", "p2")]:
        with pytest.raises(LeaseError, match="PERMISSION_DENIED"):
            prepare_shard(scheduler_db, config, project=project, authorized=authorized)
    with pytest.raises(DatasetError, match="DATASET_REF_MISMATCH"):
        prepare_shard(
            scheduler_db,
            DatasetExecutionConfig.model_validate(
                {"dataset_ref": {**ref, "content_sha256": "0" * 64}}
            ),
        )
    with pytest.raises(LeaseError, match="DATASET_POLICY_UNSUPPORTED"):
        prepare_shard(
            scheduler_db,
            DatasetExecutionConfig.model_validate(
                {"dataset_ref": ref, "read_policy": {"mode": "reusable"}}
            ),
        )
    with pytest.raises(LeaseError, match="ACCOUNTS_UNAVAILABLE"):
        prepare_shard(scheduler_db, config, accounts=AccountDemand(pool_id="missing", count=1))
    with psycopg.connect(scheduler_db) as db:
        for table in (
            "dataset_versions",
            "dataset_allocations",
            "resource_leases",
            "outbox_events",
        ):
            assert db.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
            ).fetchone() == (0,)
        db.execute(
            """
            INSERT INTO dataset_versions
                (project_id, dataset_id, version, content_sha256, schema_sha256, row_count)
            VALUES ('p1', 'orders', 1, %s, %s, 2)
            """,
            ("0" * 64, config.dataset_ref.schema_sha256),
        )
    with pytest.raises(LeaseError, match="DATASET_VERSION_MISMATCH"):
        prepare_shard(scheduler_db, config)
    with psycopg.connect(scheduler_db) as db:
        assert db.execute("SELECT content_sha256, next_row FROM dataset_versions").fetchone() == (
            "0" * 64,
            0,
        )
        db.execute("UPDATE parameter_dataset_versions SET content = %s", (b"account\nbroken\n",))
    with pytest.raises(DatasetError, match="DATASET_VERSION_CORRUPT"):
        prepare_shard(scheduler_db, config)
    with psycopg.connect(scheduler_db) as db:
        assert db.execute("SELECT count(*) FROM resource_leases").fetchone() == (0,)


ADMIN_TOKEN = "C" * 43
MEMBERS = f"{PROJECT}/members"
AUDIT = f"{PROJECT}/audit-logs"


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def managed_replicas(dataset_dsn, monkeypatch):
    catalog = Path(os.environ["PTS_PROJECT_MEMBERS_FILE"])
    entries = json.loads(catalog.read_text())
    entries.extend(
        {
            "member_id": member_id,
            "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
            "project_roles": roles,
        }
        for member_id, token, roles in (
            ("admin", ADMIN_TOKEN, {"p1": "admin"}),
            ("other-admin", "D" * 43, {"p2": "admin"}),
            ("new", "E" * 43, {}),
        )
    )
    catalog.write_text(json.dumps(entries))
    monkeypatch.setenv("PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN", dataset_dsn)
    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_from_environment()), base_url="http://first"
        ) as first,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_from_environment()), base_url="http://second"
        ) as second,
    ):
        yield first, second


@pytest.mark.anyio
async def test_membership_changes_apply_across_replicas(managed_replicas):
    first, second = managed_replicas
    admin = bearer(ADMIN_TOKEN)
    new = bearer("E" * 43)
    url = f"{UPLOAD}/1"
    assert (
        await second.put(url, headers={**CSV, **new}, content=b"account\na\n")
    ).status_code == 403
    assert (await first.get(MEMBERS, headers=admin)).json() == {
        "items": [{"member_id": "admin", "role": "admin"}, {"member_id": "qa", "role": "operator"}],
        "next_after": None,
    }
    assert (await first.put(f"{MEMBERS}/new", headers=admin, json={"role": "editor"})).json() == {
        "member_id": "new",
        "role": "editor",
    }
    uploaded = await second.put(url, headers={**CSV, **new}, content=b"account\na\n")
    assert uploaded.status_code == 200
    config = {"dataset_ref": uploaded.json()["ref"]}
    assert (await second.post(CONFIG, headers=OPERATOR_AUTH, json=config)).status_code == 200
    for _ in range(2):
        assert (await first.delete(f"{MEMBERS}/qa", headers=admin)).status_code == 204
    assert (await second.post(CONFIG, headers=OPERATOR_AUTH, json=config)).status_code == 403
    assert (await second.post(CONFIG, headers=AUTH, json=config)).status_code == 200
    assert (
        await first.put(f"{MEMBERS}/new", headers=admin, json={"role": "editor"})
    ).status_code == 200
    response = await second.get(AUDIT, headers=admin)
    assert response.status_code == 200
    events = response.json()["items"]
    assert [
        (
            e["project_id"],
            e["actor_member_id"],
            e["target_member_id"],
            e["before_role"],
            e["after_role"],
        )
        for e in events
    ] == [("p1", "admin", "new", None, "editor"), ("p1", "admin", "qa", "operator", None)]
    assert all(e["occurred_at"] for e in events)
    assert "token" not in response.text
    assert (await second.get(AUDIT.replace("/p1/", "/p2/"), headers=bearer("D" * 43))).json() == {
        "items": [],
        "next_after": None,
    }
    assert (await second.get(AUDIT, headers=admin, params={"after": events[0]["event_id"]})).json()[
        "items"
    ] == events[1:]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_from_environment()), base_url="http://restart"
    ) as restarted:
        assert (await restarted.post(CONFIG, headers=OPERATOR_AUTH, json=config)).status_code == 403
        assert (await restarted.get(AUDIT, headers=admin)).json() == response.json()


@pytest.mark.anyio
async def test_membership_authorizes_before_body_and_restricts_admins(managed_replicas):
    first, _ = managed_replicas
    admin = bearer(ADMIN_TOKEN)
    admin_url = f"{MEMBERS}/admin"

    async def unread_body():
        pytest.fail("denied request consumed the body")
        yield b""

    for headers, status in (({}, 401), (AUTH, 403), (OPERATOR_AUTH, 403), (bearer("D" * 43), 403)):
        response = await first.put(f"{MEMBERS}/new", headers=headers, content=unread_body())
        assert response.status_code == status
        assert (await first.get(MEMBERS, headers=headers)).status_code == status
        assert (await first.get(AUDIT, headers=headers)).status_code == status
    assert (await first.put(admin_url, headers=admin, json={"role": "viewer"})).status_code == 409
    assert (await first.delete(admin_url, headers=admin)).status_code == 409
    assert (
        await first.put(f"{MEMBERS}/absent", headers=admin, json={"role": "editor"})
    ).status_code == 404
    assert (
        await first.put(f"{MEMBERS}/new", headers=admin, json={"role": "admin"})
    ).status_code == 422
    response = await first.put(
        f"{MEMBERS}/new",
        headers={**admin, "Content-Type": "application/json"},
        content=b'{"role":"viewer","role":"editor"}',
    )
    assert response.json() == {"detail": {"code": "PROJECT_MEMBER_ROLE_INVALID"}}
    assert (await first.get(AUDIT, headers=admin)).json()["items"] == []


@pytest.mark.anyio
async def test_membership_serializes_changes_and_rolls_back_with_audit(
    managed_replicas, dataset_dsn
):
    first, second = managed_replicas
    admin = bearer(ADMIN_TOKEN)
    target = f"{MEMBERS}/qa"
    responses = await asyncio.gather(
        *(
            client.put(target, headers=admin, json={"role": role})
            for client, role in ((first, "viewer"), (second, "editor"))
        )
    )
    assert all(response.status_code == 200 for response in responses)
    events = (await first.get(AUDIT, headers=admin)).json()["items"]
    assert [event["before_role"] for event in events] == ["operator", events[0]["after_role"]]
    assert {event["after_role"] for event in events} == {"viewer", "editor"}
    assert (await first.get(MEMBERS, headers=admin, params={"after": "admin"})).json()["items"] == [
        {"member_id": "qa", "role": events[-1]["after_role"]}
    ]

    with psycopg.connect(dataset_dsn) as db:
        db.execute(
            "ALTER TABLE project_membership_audit ADD CHECK (after_role IS NOT NULL) NOT VALID"
        )
    denied = await second.delete(target, headers=admin)
    assert denied.status_code == 503
    assert (await first.get(AUDIT, headers=admin)).json()["items"] == events
    assert (await second.get(MEMBERS, headers=admin)).json()["items"][-1]["role"] == events[-1][
        "after_role"
    ]

    with psycopg.connect(dataset_dsn) as db:
        db.execute("ALTER TABLE project_member_roles RENAME TO unavailable")
    unavailable = await second.post(CONFIG, headers=OPERATOR_AUTH, json={})
    assert unavailable.status_code == 503
    assert unavailable.json() == {"detail": {"code": "PROJECT_MEMBERSHIP_UNAVAILABLE"}}


@pytest.mark.anyio
async def test_revocation_survives_removing_last_admin(managed_replicas):
    first, _ = managed_replicas
    uploaded = await first.put(f"{UPLOAD}/1", headers=CSV, content=b"account\na\n")
    config = {"dataset_ref": uploaded.json()["ref"]}
    assert (await first.post(CONFIG, headers=OPERATOR_AUTH, json=config)).status_code == 200
    assert (await first.delete(f"{MEMBERS}/qa", headers=bearer(ADMIN_TOKEN))).status_code == 204

    catalog = Path(os.environ["PTS_PROJECT_MEMBERS_FILE"])
    entries = json.loads(catalog.read_text())
    catalog.write_text(json.dumps([entry for entry in entries if entry["member_id"] != "admin"]))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_from_environment()), base_url="http://updated"
    ) as updated:
        assert (await updated.post(CONFIG, headers=OPERATOR_AUTH, json=config)).status_code == 403
        assert (await updated.get(MEMBERS, headers=bearer(ADMIN_TOKEN))).status_code == 401
        assert (await updated.post(CONFIG, headers=AUTH, json=config)).status_code == 200


@pytest.mark.anyio
async def test_membership_paginates_both_lists(managed_replicas, dataset_dsn):
    catalog = Path(os.environ["PTS_PROJECT_MEMBERS_FILE"])
    entries = json.loads(catalog.read_text())
    entries.extend(
        {
            "member_id": f"m{i:03d}",
            "token_sha256": hashlib.sha256(f"member {i}".encode()).hexdigest(),
            "project_roles": {"p1": "viewer"},
        }
        for i in range(101)
    )
    catalog.write_text(json.dumps(entries))
    with psycopg.connect(dataset_dsn) as db:
        db.execute("""
            INSERT INTO project_membership_audit
                (project_id, actor_member_id, target_member_id, after_role)
            SELECT 'p1', 'admin', lpad(i::text, 3, '0'), 'viewer'
            FROM generate_series(0, 100) AS i
        """)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_from_environment()), base_url="http://pages"
    ) as client:
        for path, key, total in ((MEMBERS, "member_id", 103), (AUDIT, "event_id", 101)):
            headers = bearer(ADMIN_TOKEN)
            first = (await client.get(path, headers=headers)).json()
            assert len(first["items"]) == 100
            assert first["next_after"] == first["items"][-1][key]
            second = (
                await client.get(path, headers=headers, params={"after": first["next_after"]})
            ).json()
            assert second["next_after"] is None
            keys = [item[key] for item in first["items"] + second["items"]]
            assert len(keys) == total
            assert keys == sorted(set(keys))


@pytest.fixture
def execution_approval_file(tmp_path, monkeypatch):
    approval = {
        "environment": "UAT",
        "plan_sha256": "a" * 64,
        "target_origins": ["https://api.example.test"],
    }
    path = tmp_path / "execution-approvals.json"
    path.write_text(json.dumps([{"project_id": "p1", **approval}]))
    monkeypatch.setenv("PTS_EXECUTION_APPROVALS_FILE", str(path))
    return approval


@pytest.mark.anyio
async def test_execution_authorization_uses_live_role_on_each_replica(
    execution_approval_file, managed_replicas
):
    first, second = managed_replicas
    url = f"{PROJECT}/execution-authorization"
    admin = bearer(ADMIN_TOKEN)
    operator = bearer("E" * 43)

    async def check(client, headers):
        response = await client.post(url, headers=headers, json=execution_approval_file)
        return response.status_code

    assert await check(first, admin) == 204
    assert await check(second, operator) == 403
    change = await first.put(f"{MEMBERS}/new", headers=admin, json={"role": "operator"})
    assert change.status_code == 200
    assert await check(second, operator) == 204
    assert (await first.delete(f"{MEMBERS}/new", headers=admin)).status_code == 204
    assert await check(second, operator) == 403


ADMISSION = f"{PROJECT}/dataset-execution-admission"
EXECUTION_AUDIT = f"{PROJECT}/execution-audit-logs"


def admission_plan(ref, *, project="p1", url="https://Shop.example:443/v1", path="/orders"):
    snapshot = resolve_http(
        HttpRequestSpec(project_id=project, request_id="orders", path=path),
        (Layer(scope="environment", config=HttpConfig(base_url=url)),),
    )
    return {
        "schema_version": 1,
        "snapshot": snapshot.model_dump(mode="json"),
        "dataset": DatasetExecutionConfig(dataset_ref=ref).model_dump(mode="json"),
    }


def configure_admission(monkeypatch, tmp_path, plan, origin="https://shop.example"):
    approvals = tmp_path / "execution-approvals.json"
    approvals.write_text(
        json.dumps(
            [
                {
                    "project_id": "p1",
                    "environment": "SIT",
                    "plan_sha256": checksum(plan),
                    "target_origins": [origin],
                }
            ]
        )
    )
    monkeypatch.setenv("PTS_EXECUTION_APPROVALS_FILE", str(approvals))


@pytest.mark.anyio
@pytest.mark.parametrize(
    "origin,status,decision",
    [
        ("https://shop.example", 204, "authorized"),
        ("https://different.example", 403, "execution_not_approved"),
        ("https://shop.example:8443", 204, "authorized"),
    ],
)
async def test_plan_admission_derives_approval_and_persists_decision(
    origin, status, decision, managed_replicas, dataset_dsn, tmp_path, monkeypatch
):
    first, second = managed_replicas
    uploaded = await first.put(f"{UPLOAD}/1", headers=CSV, content=b"account\na\n")
    ref = uploaded.json()["ref"]
    url = (
        "https://Shop.example:8443/v1"
        if origin.endswith(":8443")
        else "https://Shop.example:443/v1"
    )
    plan = admission_plan(ref, url=url)
    configure_admission(monkeypatch, tmp_path, plan, origin)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_from_environment()), base_url="http://third"
    ) as third:
        result = await third.post(
            ADMISSION, headers=OPERATOR_AUTH, json={"environment": "SIT", "plan": plan}
        )
        assert result.status_code == status
        assert "shop.example" not in result.text
        changed = {
            **plan,
            "dataset": {
                **plan["dataset"],
                "read_policy": {
                    **plan["dataset"]["read_policy"],
                    "order": "random",
                    "seed": 8,
                },
            },
        }
        assert (
            await third.post(
                ADMISSION, headers=OPERATOR_AUTH, json={"environment": "SIT", "plan": changed}
            )
        ).status_code == 403
        assert (
            await third.post(
                ADMISSION,
                headers=OPERATOR_AUTH,
                json={"environment": "SIT", "plan": plan, "plan_sha256": checksum(plan)},
            )
        ).status_code == 422
        invalid = {**plan, "snapshot": {**plan["snapshot"], "digest": "a" * 64}}
        assert (
            await third.post(
                ADMISSION, headers=OPERATOR_AUTH, json={"environment": "SIT", "plan": invalid}
            )
        ).status_code == 422
        assert (
            await third.post(
                ADMISSION, headers=OPERATOR_AUTH, json={"environment": "PRO", "plan": plan}
            )
        ).status_code == 422

    assert (await second.get(EXECUTION_AUDIT, headers=OPERATOR_AUTH)).status_code == 403
    assert (await second.get(EXECUTION_AUDIT, headers=bearer("D" * 43))).status_code == 403
    page = await second.get(EXECUTION_AUDIT, headers=bearer(ADMIN_TOKEN))
    assert page.status_code == 200
    entry, rejected = page.json()["items"]
    assert (entry["actor_member_id"], entry["plan_sha256"], entry["decision"]) == (
        "qa",
        checksum(plan),
        decision,
    )
    assert rejected["decision"] == "execution_not_approved"
    assert "shop.example" not in page.text
    with psycopg.connect(dataset_dsn) as db:
        for table in ("resource_leases", "outbox_events", "runner_commands"):
            assert db.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
            ).fetchone() == (0,)


@pytest.mark.anyio
async def test_plan_admission_rejects_foreign_assets_and_changed_snapshot(
    managed_replicas, tmp_path, monkeypatch
):
    first, second = managed_replicas
    uploaded = await first.put(f"{UPLOAD}/1", headers=CSV, content=b"account\na\n")
    ref = uploaded.json()["ref"]
    configure_admission(monkeypatch, tmp_path, admission_plan(ref))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_from_environment()), base_url="http://third"
    ) as third:
        for plan, code in (
            (admission_plan(ref, project="p2"), "PERMISSION_DENIED"),
            (admission_plan({**ref, "project_id": "p2"}), "PERMISSION_DENIED"),
            (admission_plan(ref, path="/different"), "EXECUTION_NOT_APPROVED"),
        ):
            result = await third.post(
                ADMISSION, headers=OPERATOR_AUTH, json={"environment": "SIT", "plan": plan}
            )
            assert result.status_code == 403
            assert result.json()["detail"]["code"] == code
    page = await second.get(EXECUTION_AUDIT, headers=bearer(ADMIN_TOKEN))
    (item,) = page.json()["items"]
    assert item["decision"] == "execution_not_approved"
    next_page = await second.get(
        EXECUTION_AUDIT, headers=bearer(ADMIN_TOKEN), params={"after": item["event_id"]}
    )
    assert next_page.json() == {"items": [], "next_after": None}


@pytest.mark.anyio
async def test_plan_admission_rechecks_role_after_body_and_requires_audit(
    managed_replicas, dataset_dsn, tmp_path, monkeypatch
):
    first, second = managed_replicas
    uploaded = await first.put(f"{UPLOAD}/1", headers=CSV, content=b"account\na\n")
    plan = admission_plan(uploaded.json()["ref"])
    configure_admission(monkeypatch, tmp_path, plan)
    payload = {"environment": "SIT", "plan": plan}
    admin = bearer(ADMIN_TOKEN)

    async def revoke_after_body_starts():
        assert (await first.delete(f"{MEMBERS}/qa", headers=admin)).status_code == 204
        yield json.dumps(payload).encode()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_from_environment()), base_url="http://third"
    ) as third:
        result = await third.post(
            ADMISSION,
            headers={**OPERATOR_AUTH, "Content-Type": "application/json"},
            content=revoke_after_body_starts(),
        )
        assert result.status_code == 403
        assert result.json()["detail"]["code"] == "PERMISSION_DENIED"
        result = await third.post(
            ADMISSION,
            headers=OPERATOR_AUTH,
            content=revoke_after_body_starts(),
        )
        assert result.status_code == 403
        page = await second.get(EXECUTION_AUDIT, headers=admin)
        assert [item["decision"] for item in page.json()["items"]] == ["permission_denied"]

        assert (
            await first.put(f"{MEMBERS}/qa", headers=admin, json={"role": "operator"})
        ).is_success
        with psycopg.connect(dataset_dsn) as db:
            db.execute("ALTER TABLE project_execution_audit ADD CHECK (false) NOT VALID")
        result = await third.post(ADMISSION, headers=OPERATOR_AUTH, json=payload)
        assert result.status_code == 503


@pytest.mark.anyio
@pytest.mark.parametrize("asset_storage", ["sqlite", "postgres"])
async def test_plan_admission_binds_only_the_fixed_published_asset(
    asset_storage, managed_replicas, dataset_dsn, tmp_path, monkeypatch
):
    if asset_storage == "sqlite":
        monkeypatch.delenv("PTS_DATASET_POSTGRES_DSN")
        monkeypatch.setenv("PTS_DATASET_DB", str(tmp_path / "admission.sqlite"))

    def no_target_network(*_args, **_kwargs):
        pytest.fail("admission must not resolve or contact a target")

    monkeypatch.setattr(socket, "getaddrinfo", no_target_network)
    monkeypatch.setattr(socket.socket, "connect", no_target_network)
    admin = bearer(ADMIN_TOKEN)
    asset = f"{PROJECT}/apis/orders/versions"
    draft = {
        "spec": {"project_id": "p1", "request_id": "orders", "path": "/orders"},
        "config": {
            "base_url": "https://shop.example",
            "headers": [{"name": "Authorization", "value": {"secret_id": "ref", "version": 2}}],
        },
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_from_environment()), base_url="http://assets"
    ) as assets:
        uploaded = await assets.put(f"{UPLOAD}/1", headers=CSV, content=b"account\na\n")
        assert uploaded.status_code == 200
        dataset = DatasetExecutionConfig(dataset_ref=uploaded.json()["ref"]).model_dump(mode="json")

        async def save_version(version, *, publish):
            path = f"{asset}/{version}"
            saved = await assets.put(path, headers=admin, json=draft)
            assert saved.status_code == 200
            content = {"content_sha256": saved.json()["content_sha256"]}
            if not publish:
                return {"project_id": "p1", "request_id": "orders", "version": version, **content}
            published = await assets.put(f"{path}/publication", headers=admin, json=content)
            assert published.status_code == 200
            return published.json()

        async def snapshot(version, publication):
            result = await assets.get(
                f"{asset}/{version}/publication/snapshot",
                headers=admin,
                params={"content_sha256": publication["content_sha256"]},
            )
            assert result.status_code == 200
            return result.json()

        original = await save_version(1, publish=True)
        later = await save_version(2, publish=True)
        draft_only = await save_version(3, publish=False)
        plan = {"schema_version": 1, "snapshot": await snapshot(1, original), "dataset": dataset}
        later_plan = {**plan, "snapshot": await snapshot(2, later)}

    assert original["content_sha256"] == later["content_sha256"]
    assert checksum(plan) != checksum(later_plan)
    configure_admission(monkeypatch, tmp_path, plan)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_from_environment()), base_url="http://admission"
    ) as admission:
        selection = {"publication": original, "dataset": dataset}

        async def submit(plan_input, *, headers=OPERATOR_AUTH, environment="SIT"):
            return await admission.post(
                ADMISSION, headers=headers, json={"environment": environment, "plan": plan_input}
            )

        admitted = await submit(selection)
        assert admitted.status_code == 204, admitted.text
        assert admitted.content == b""

        foreign_dataset = {**dataset, "dataset_ref": {**dataset["dataset_ref"], "project_id": "p2"}}
        for candidate, status, code in (
            ({**selection, "publication": later}, 403, "EXECUTION_NOT_APPROVED"),
            (
                {**selection, "publication": draft_only},
                404,
                "HTTP_REQUEST_DRAFT_PUBLICATION_NOT_FOUND",
            ),
            (
                {**selection, "publication": {**original, "content_sha256": "a" * 64}},
                409,
                "HTTP_REQUEST_DRAFT_REF_MISMATCH",
            ),
            (
                {**selection, "publication": {**original, "project_id": "p2"}},
                403,
                "PERMISSION_DENIED",
            ),
            ({**selection, "dataset": foreign_dataset}, 403, "PERMISSION_DENIED"),
            (plan, 422, "DATASET_EXECUTION_ADMISSION_INVALID"),
            (
                {**selection, "snapshot": plan["snapshot"]},
                422,
                "DATASET_EXECUTION_ADMISSION_INVALID",
            ),
        ):
            result = await submit(candidate)
            assert result.status_code == status
            assert result.json() == {"detail": {"code": code}}

        assert (await submit(selection, headers=AUTH)).status_code == 403
        assert (await submit(selection, environment="UAT")).status_code == 403
        assert (await submit(selection, environment="PRO")).status_code == 422

    _, other_replica = managed_replicas
    page = await other_replica.get(EXECUTION_AUDIT, headers=admin)
    assert page.status_code == 200
    assert [
        (item["actor_member_id"], item["environment"], item["plan_sha256"], item["decision"])
        for item in page.json()["items"]
    ] == [
        ("qa", "SIT", checksum(plan), "authorized"),
        ("qa", "SIT", checksum(later_plan), "execution_not_approved"),
        ("qa", "UAT", checksum(plan), "execution_not_approved"),
    ]
    with psycopg.connect(dataset_dsn) as db:
        for table in ("resource_leases", "outbox_events", "runner_commands"):
            assert db.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
            ).fetchone() == (0,)


def formal_submission(dsn, *, url="https://Shop.example:443/v1", render=False):
    store = PostgresDatasetVersionStore(dsn)
    metadata = store.upload(
        "p1",
        DatasetDefinition(
            project_id="p1",
            dataset_id="orders",
            version=1,
            format="csv",
            columns=[{"name": "account"}],
        ),
        b"account\nskipped-a\nskipped-b\nold/alpha\nold bravo\nspare-a\nspare-b\n"
        if render
        else b"account\na\nb\n",
    )
    plan = admission_plan(metadata.ref.model_dump(mode="json"), url=url)
    if render:
        snapshot = resolve_http(
            HttpRequestSpec(
                project_id="p1",
                request_id="orders",
                method="POST",
                path="/orders/${data.account}",
                query=[{"name": "a", "value": "${data.account}"}],
                body_json='{"account":"${data.account}"}',
            ),
            (
                Layer(
                    scope="environment",
                    config=HttpConfig(
                        base_url=url,
                        headers=[Header(name="x-account", value="${data.account}")],
                    ),
                ),
            ),
        )
        plan["snapshot"] = snapshot.model_dump(mode="json")
        plan["dataset"]["read_policy"]["exhaustion"] = "stop_chain"
    submission = DatasetExecutionAdmission.model_validate({"environment": "SIT", "plan": plan})
    approval = ExecutionApproval(
        project_id="p1", **submission.plan.authorization("p1", "SIT").model_dump()
    )
    return submission, approval


def reserve_formal(dsn, ledger, submission, *, attempt=1, accounts=None, rows=2):
    return reserve_dataset_plan(
        PostgresDatasetVersionStore(dsn),
        ledger,
        "qa",
        submission,
        key=LeaseKey(project_id="p1", run_id="r", shard_id="s1", attempt=attempt),
        node_id="n",
        resources=Resources(cpu_millicores=1, memory_bytes=1),
        ttl_seconds=30,
        rows=rows,
        accounts=accounts,
    )


@pytest.fixture
def published_reservation(scheduler_db, monkeypatch):
    def no_target_network(*_args, **_kwargs):
        pytest.fail("formal reservation and staging must not resolve or contact a target")

    monkeypatch.setattr(socket, "getaddrinfo", no_target_network)
    monkeypatch.setattr(socket.socket, "connect", no_target_network)
    dsn = scheduler_db
    drafts = HttpDraftVersionStore(
        PostgresVersionRows(dsn, VersionTable.HTTP_DRAFT),
        PostgresVersionRows(dsn, VersionTable.HTTP_PUBLICATION),
    )
    draft = HttpRequestDraft.model_validate(
        {
            "spec": {"project_id": "p1", "request_id": "orders", "path": "/orders"},
            "config": {
                "base_url": "https://shop.example",
                "headers": [
                    {"name": "Authorization", "value": {"secret_id": "synthetic", "version": 2}},
                ],
            },
        }
    )
    original = drafts.save("p1", "orders", 1, draft)
    publication = drafts.publish("p1", "orders", 1, original.content_sha256)
    legacy, _ = formal_submission(dsn)
    selection = {
        "environment": "SIT",
        "plan": {
            "publication": publication.model_dump(mode="json"),
            "dataset": legacy.plan.dataset.model_dump(mode="json"),
        },
    }
    snapshot = drafts.snapshot_published("p1", "orders", 1, original.content_sha256)
    plan = {
        "schema_version": 1,
        "snapshot": snapshot.model_dump(mode="json"),
        "dataset": selection["plan"]["dataset"],
    }
    approval = ExecutionApproval(
        project_id="p1",
        environment="SIT",
        plan_sha256=checksum(plan),
        target_origins=("https://shop.example",),
    )
    membership = PostgresProjectMembership(dsn)
    membership.replace_execution_approvals("p1", (approval,))
    ledger = PostgresLeaseStore(dsn, execution_members=lambda: {"qa": {"p1": "operator"}})
    with psycopg.connect(dsn) as db:
        db.execute("INSERT INTO account_pools VALUES ('p1', 'pool')")
        db.execute("INSERT INTO test_accounts VALUES ('p1', 'synthetic', 'pool', 'ref')")
    return drafts, draft, selection, plan, membership, ledger


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ("project", "PERMISSION_DENIED"),
        ("digest", "HTTP_REQUEST_DRAFT_REF_MISMATCH"),
        ("unpublished", "HTTP_REQUEST_DRAFT_PUBLICATION_NOT_FOUND"),
        ("marker", "HTTP_REQUEST_DRAFT_VERSION_CORRUPT"),
        ("draft", "HTTP_REQUEST_DRAFT_VERSION_CORRUPT"),
        ("version", "EXECUTION_NOT_APPROVED"),
        ("environment", "EXECUTION_NOT_APPROVED"),
        ("origin", "EXECUTION_NOT_APPROVED"),
        ("approval", "EXECUTION_NOT_APPROVED"),
        ("role", "PERMISSION_DENIED"),
        ("audit", None),
    ],
)
def test_published_formal_reservation_rejects_without_partial_writes(
    scheduler_db, published_reservation, change, error
):
    dsn = scheduler_db
    drafts, draft, selection, plan, membership, ledger = published_reservation
    reference = selection["plan"]["publication"]
    if change == "project":
        reference["project_id"] = "p2"
    elif change == "digest":
        reference["content_sha256"] = "0" * 64
    elif change in ("unpublished", "version"):
        saved = drafts.save("p1", "orders", 2, draft)
        assert saved.content_sha256 == reference["content_sha256"]
        reference["version"] = 2
        if change == "version":
            drafts.publish("p1", "orders", 2, saved.content_sha256)
    elif change == "origin":
        membership.replace_execution_approvals(
            "p1",
            (
                ExecutionApproval(
                    project_id="p1",
                    environment="SIT",
                    plan_sha256=checksum(plan),
                    target_origins=("https://other.example",),
                ),
            ),
        )
    elif change == "approval":
        membership.replace_execution_approvals("p1", ())
    elif change == "environment":
        selection["environment"] = "UAT"
    elif change == "role":
        membership.change("p1", "admin", "qa", "operator", None)
    elif change in ("marker", "draft"):
        table = "http_api_publications" if change == "marker" else "http_draft_versions"
        with psycopg.connect(dsn) as db:
            db.execute(
                sql.SQL("UPDATE {} SET content = %s").format(sql.Identifier(table)), (b"bad",)
            )
    elif change == "audit":
        with psycopg.connect(dsn) as db:
            db.execute("ALTER TABLE project_execution_audit ADD CHECK (decision <> 'authorized')")

    submission = DatasetExecutionAdmissionRequest.model_validate(selection)
    exception = LeaseError if error else psycopg.errors.CheckViolation
    with pytest.raises(exception, match=error):
        reserve_formal(dsn, ledger, submission, accounts=AccountDemand(pool_id="pool", count=1))
    with psycopg.connect(dsn) as db:
        for table in (
            "scheduled_runs",
            "lease_shards",
            "resource_leases",
            "dataset_allocations",
            "account_leases",
            "dataset_execution_plans",
            "outbox_events",
            "runner_commands",
        ):
            assert db.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
            ).fetchone() == (0,)
    audited = change in ("version", "environment", "origin", "approval", "role")
    assert [event.decision for event in membership.execution_audit("p1", 0).items] == (
        [error.lower()] if audited else []
    )


def test_published_formal_reservation_persists_original_plan(scheduler_db, published_reservation):
    dsn = scheduler_db
    drafts, draft, selection, plan, membership, ledger = published_reservation
    with pytest.raises(ValidationError):
        DatasetExecutionAdmissionRequest.model_validate(
            {**selection, "plan": {**selection["plan"], "snapshot": plan["snapshot"]}}
        )
    with pytest.raises(ValidationError):
        DatasetExecutionAdmissionRequest.model_validate({**selection, "plan": plan})

    newer = drafts.save(
        "p1",
        "orders",
        2,
        draft.model_copy(update={"config": HttpConfig(base_url="https://v2.example")}),
    )
    drafts.publish("p1", "orders", 2, newer.content_sha256)
    submission = DatasetExecutionAdmissionRequest.model_validate(selection)
    accounts = AccountDemand(pool_id="pool", count=1)
    grant = reserve_formal(dsn, ledger, submission, accounts=accounts)
    other_ledger = PostgresLeaseStore(dsn, execution_members=lambda: {"qa": {"p1": "operator"}})
    assert reserve_formal(dsn, other_ledger, submission, accounts=accounts) == grant
    token = grant.lease.fencing_token
    digest = checksum(plan)
    with psycopg.connect(dsn) as db:
        assert db.execute(
            "SELECT fencing_token, actor_member_id, environment, plan_sha256, plan "
            "FROM dataset_execution_plans"
        ).fetchall() == [(token, "qa", "SIT", digest, plan)]
        assert db.execute(
            "SELECT fencing_token, event_type, completed_at FROM outbox_events"
        ).fetchall() == [(token, "formal_reserved", None)]
        assert db.execute(
            "SELECT fencing_token, start_row, end_row FROM dataset_allocations"
        ).fetchall() == [(token, 0, 2)]
        assert db.execute("SELECT fencing_token, account_id FROM account_leases").fetchall() == [
            (token, "synthetic")
        ]
        assert db.execute("SELECT count(*) FROM runner_commands").fetchone() == (0,)
    assert [
        (event.phase, event.plan_sha256, event.fencing_token, event.decision)
        for event in membership.execution_audit("p1", 0).items
    ] == [("reservation", digest, token, "authorized")] * 2


def test_legacy_formal_reservation_preserves_original_binding(scheduler_db):
    dsn = scheduler_db
    submission, approval = formal_submission(dsn)
    membership = PostgresProjectMembership(dsn)
    membership.replace_execution_approvals("p1", (approval,))
    ledger = PostgresLeaseStore(dsn, execution_members=lambda: {"qa": {"p1": "operator"}})
    grant = reserve_formal(dsn, ledger, submission)
    assert reserve_formal(dsn, ledger, submission) == grant
    with psycopg.connect(dsn) as db:
        assert db.execute(
            "SELECT fencing_token, plan_sha256, plan FROM dataset_execution_plans"
        ).fetchall() == [
            (
                grant.lease.fencing_token,
                approval.plan_sha256,
                submission.plan.model_dump(mode="json"),
            )
        ]


@pytest.mark.parametrize(
    ("change", "decision"),
    [
        ("new_publication", "authorized"),
        ("approval_revoked", "execution_not_approved"),
        ("other_version_approved", "execution_not_approved"),
        ("other_origin_approved", "execution_not_approved"),
        ("role_revoked", "permission_denied"),
        ("actor_changed", "permission_denied"),
        ("stored_digest", "execution_plan_invalid"),
        ("snapshot_digest", "execution_plan_invalid"),
        ("publication_status_missing", "execution_plan_invalid"),
        ("publication_version", "execution_plan_invalid"),
        ("publication_digest", "execution_plan_invalid"),
        ("publication_project", "execution_plan_invalid"),
        ("publication_request", "execution_plan_invalid"),
    ],
)
def test_published_formal_staging_rechecks_original_binding(
    scheduler_db, published_reservation, change, decision
):
    dsn = scheduler_db
    drafts, draft, selection, plan, membership, ledger = published_reservation
    submission = DatasetExecutionAdmissionRequest.model_validate(selection)
    token = reserve_formal(dsn, ledger, submission).lease.fencing_token
    digest = checksum(plan)
    audited_actor = "qa"
    audited_digest = digest
    worker = PostgresLeaseStore(dsn, execution_members=lambda: {"qa": {"p1": "operator"}})
    with psycopg.connect(dsn) as db:
        db.execute("INSERT INTO runner_nodes VALUES ('other', 'h', 10, 10, 10, 10, 10, 2)")
    for node in ("n", "other"):
        worker.register_runner(
            RunnerRegistration(node_id=node, node_name=node, agent_version="test")
        )
    assert PostgresLeaseStore(dsn).deliver_runner_command() == "empty"
    if change in ("new_publication", "other_version_approved"):
        saved = drafts.save("p1", "orders", 2, draft)
        drafts.publish("p1", "orders", 2, saved.content_sha256)
        snapshot = drafts.snapshot_published("p1", "orders", 2, saved.content_sha256)
        assert snapshot.digest != plan["snapshot"]["digest"]
        if change == "other_version_approved":
            digest_v2 = checksum({**plan, "snapshot": snapshot.model_dump(mode="json")})
            membership.replace_execution_approvals(
                "p1",
                (
                    ExecutionApproval(
                        project_id="p1",
                        environment="SIT",
                        plan_sha256=digest_v2,
                        target_origins=("https://shop.example",),
                    ),
                ),
            )
    elif change == "approval_revoked":
        membership.replace_execution_approvals("p1", ())
    elif change == "other_origin_approved":
        membership.replace_execution_approvals(
            "p1",
            (
                ExecutionApproval(
                    project_id="p1",
                    environment="SIT",
                    plan_sha256=digest,
                    target_origins=("https://other.example",),
                ),
            ),
        )
    elif change == "role_revoked":
        membership.change("p1", "admin", "qa", "operator", None)
    else:
        with psycopg.connect(dsn) as db:
            if change == "stored_digest":
                audited_digest = "0" * 64
                db.execute("UPDATE dataset_execution_plans SET plan_sha256 = %s", (audited_digest,))
            elif change == "actor_changed":
                audited_actor = "unknown"
                db.execute(
                    "UPDATE dataset_execution_plans SET actor_member_id = %s", (audited_actor,)
                )
            else:
                snapshot = plan["snapshot"]
                publication = snapshot["payload"]["publication"]
                if change == "snapshot_digest":
                    snapshot["digest"] = "0" * 64
                    audited_digest = checksum(plan)
                elif change == "publication_status_missing":
                    del publication["status"]
                else:
                    field, value = {
                        "publication_version": ("version", 2),
                        "publication_digest": ("content_sha256", "0" * 64),
                        "publication_project": ("project_id", "p2"),
                        "publication_request": ("request_id", "other"),
                    }[change]
                    publication[field] = value
                    snapshot["digest"] = checksum(snapshot["payload"])
                    if change in ("publication_project", "publication_request"):
                        audited_digest = checksum(plan)
                db.execute(
                    "UPDATE dataset_execution_plans SET plan = %s, plan_sha256 = %s",
                    (Jsonb(plan), audited_digest),
                )

    outcome = "delivered" if decision == "authorized" else "discarded"
    assert worker.deliver_runner_command() == outcome
    assert worker.deliver_runner_command() == "empty"
    assert worker.list_runner_commands("n") == ()
    assert worker.list_staged_plan_commands("n") == ()
    if outcome == "delivered":
        assert worker.list_staged_plan_commands("other", include_published=True) == ()
        commands = worker.list_staged_plan_commands("n", include_published=True)
        (command,) = commands
        assert command.lease.fencing_token == token
        assert command.submission.model_dump(mode="json") == {"environment": "SIT", "plan": plan}
        assert command.submission.plan.authorization("p1", "SIT").plan_sha256 == digest
        for node in ("n", "other"):
            with pytest.raises(LeaseError, match="RUNNER_COMMAND_NOT_FOUND"):
                worker.recheck_staged_plan_command(node, command.command_id, token)
        with pytest.raises(LeaseError, match="RUNNER_COMMAND_NOT_FOUND"):
            worker.recheck_staged_plan_command("n", command.command_id, token, allow_published=True)
    with psycopg.connect(dsn) as db:
        assert db.execute(
            "SELECT fencing_token, outcome, completed_at IS NOT NULL FROM outbox_events"
        ).fetchall() == [(token, outcome, True)]
        assert db.execute("SELECT node_id, formal FROM runner_commands").fetchall() == (
            [("n", True)] if outcome == "delivered" else []
        )
    assert [
        (event.phase, event.actor_member_id, event.plan_sha256, event.fencing_token, event.decision)
        for event in membership.execution_audit("p1", 0).items
    ] == [
        ("reservation", "qa", digest, token, "authorized"),
        ("staging", audited_actor, audited_digest, token, decision),
    ]


@pytest.mark.parametrize("phase", ["staging", "connection"])
def test_p05_serial_snapshot_cannot_use_single_snapshot_command(
    scheduler_db, published_reservation, phase
):
    dsn = scheduler_db
    drafts, draft, selection, single_plan, membership, ledger = published_reservation
    second = drafts.save(
        "p1",
        "orders",
        2,
        draft.model_copy(update={"config": HttpConfig(base_url="https://other.example")}),
    )
    second_publication = drafts.publish("p1", "orders", 2, second.content_sha256)
    scenarios = HttpScenarioDraftVersionStore(
        PostgresVersionRows(dsn, VersionTable.HTTP_SCENARIO_DRAFT), drafts
    )
    scenario = scenarios.save(
        "p1",
        "checkout",
        1,
        SerialHttpScenarioDraft.model_validate(
            {
                "mode": "serial",
                "steps": [
                    selection["plan"]["publication"],
                    second_publication.model_dump(mode="json"),
                ],
            }
        ),
    )
    snapshot = scenarios.snapshot("p1", "checkout", 1, scenario.content_sha256)
    serial_auth = serial_execution_authorization(snapshot, "SIT")
    assert serial_auth.target_origins == ("https://other.example", "https://shop.example")
    single_digest = checksum(single_plan)
    membership.replace_execution_approvals(
        "p1",
        (
            ExecutionApproval(project_id="p1", **serial_auth.model_dump()),
            ExecutionApproval(
                project_id="p1",
                environment="SIT",
                plan_sha256=single_digest,
                target_origins=("https://shop.example",),
            ),
        ),
    )
    ledger.register_runner(RunnerRegistration(node_id="n", node_name="test", agent_version="test"))
    submission = DatasetExecutionAdmissionRequest.model_validate(selection)
    fence = reserve_formal(dsn, ledger, submission).lease.fencing_token
    if phase == "connection":
        assert ledger.deliver_runner_command() == "delivered"
        (staged,) = ledger.list_staged_plan_commands("n", include_published=True)
        assert (
            ledger.recheck_staged_plan_command(
                "n", staged.command_id, fence, plan_sha256=single_digest, allow_published=True
            )
            == staged
        )

    # Seed a serial snapshot in the legacy storage envelope. There is no serial reservation API.
    with psycopg.connect(dsn) as db:
        db.execute(
            "UPDATE dataset_execution_plans SET plan = %s, plan_sha256 = %s "
            "WHERE fencing_token = %s",
            (
                Jsonb({**single_plan, "snapshot": snapshot.model_dump(mode="json")}),
                serial_auth.plan_sha256,
                fence,
            ),
        )
    if phase == "staging":
        assert ledger.deliver_runner_command() == "discarded"
        assert ledger.list_staged_plan_commands("n", include_published=True) == ()
    else:
        # Even an exact approval and the original command, node and fence cannot supply a step.
        for digest in (None, serial_auth.plan_sha256, single_digest):
            with pytest.raises(LeaseError, match="^EXECUTION_PLAN_INVALID$"):
                ledger.recheck_staged_plan_command(
                    "n", staged.command_id, fence, plan_sha256=digest, allow_published=True
                )
    last = membership.execution_audit("p1", 0).items[-1]
    assert (last.phase, last.decision, last.plan_sha256, last.fencing_token) == (
        phase,
        "execution_plan_invalid",
        serial_auth.plan_sha256,
        fence,
    )


def test_p05_staged_serial_step_identity(scheduler_db, published_reservation):
    dsn = scheduler_db
    drafts, draft, selection, single_plan, membership, ledger = published_reservation
    publication = selection["plan"]["publication"]
    other = drafts.save(
        "p1",
        "orders",
        2,
        draft.model_copy(update={"config": HttpConfig(base_url="https://example.invalid")}),
    )
    other_publication = drafts.publish("p1", "orders", 2, other.content_sha256).model_dump(
        mode="json"
    )
    scenarios = HttpScenarioDraftVersionStore(
        PostgresVersionRows(dsn, VersionTable.HTTP_SCENARIO_DRAFT), drafts
    )
    saved = scenarios.save(
        "p1",
        "checkout",
        1,
        SerialHttpScenarioDraft.model_validate(
            {"mode": "serial", "steps": [publication, publication, other_publication]}
        ),
    )
    snapshot = scenarios.snapshot("p1", "checkout", 1, saved.content_sha256)
    serial_auth = serial_execution_authorization(snapshot, "SIT")
    single_digest = checksum(single_plan)
    single_approval = ExecutionApproval(
        project_id="p1",
        environment="SIT",
        plan_sha256=single_digest,
        target_origins=("https://shop.example",),
    )
    serial_approval = ExecutionApproval(project_id="p1", **serial_auth.model_dump())
    offline = scenarios.save(
        "p1",
        "checkout",
        2,
        SerialHttpScenarioDraft.model_validate(
            {
                "mode": "serial",
                "steps": [
                    {**publication, "extract": {"token": "$.token"}},
                    {
                        **other_publication,
                        "variables": {"bearer": "${txn.token}"},
                        "synthetic_bearer_parameter": "bearer",
                    },
                ],
            }
        ),
    )
    offline_snapshot = scenarios.snapshot("p1", "checkout", 2, offline.content_sha256)
    offline_approval = serial_approval.model_copy(
        update={"plan_sha256": checksum(offline_snapshot.model_dump(mode="json"))}
    )
    membership.replace_execution_approvals(
        "p1", (single_approval, serial_approval, offline_approval)
    )
    with psycopg.connect(dsn) as db:
        db.execute("INSERT INTO runner_nodes VALUES ('other', 'h', 10, 10, 10, 10, 10, 2)")
    for node in ("n", "other"):
        ledger.register_runner(
            RunnerRegistration(node_id=node, node_name="test", agent_version="test")
        )
    submission = DatasetExecutionAdmissionRequest.model_validate(selection)
    lease = reserve_formal(dsn, ledger, submission, rows=1).lease
    fence = lease.fencing_token
    assert ledger.deliver_runner_command() == "delivered"
    (original,) = ledger.list_staged_plan_commands("n", include_published=True)
    command_id = original.command_id
    fixed = dict(
        scenario_id="checkout",
        version=1,
        content_sha256=saved.content_sha256,
        snapshot_digest=snapshot.digest,
    )
    with pytest.raises(LeaseError, match="^HTTP_SCENARIO_SYNTHETIC_BEARER_OFFLINE_ONLY$"):
        ledger.stage_serial_step_identity(
            "n",
            command_id,
            fence,
            scenario_id="checkout",
            version=2,
            content_sha256=offline.content_sha256,
            snapshot_digest=offline_snapshot.digest,
            step_number=1,
        )
    with psycopg.connect(dsn) as db:
        assert db.execute("SELECT count(*) FROM serial_step_identities").fetchone() == (0,)
    with pytest.raises(LeaseError, match="^EXECUTION_PLAN_INVALID$"):
        ledger.stage_serial_step_identity(
            "n", command_id, fence, step_number=2, **(fixed | {"snapshot_digest": "0" * 64})
        )
    with pytest.raises(LeaseError, match="^EXECUTION_PLAN_INVALID$"):
        ledger.stage_serial_step_identity("n", command_id, fence, step_number=3, **fixed)
    identity = ledger.stage_serial_step_identity("n", command_id, fence, step_number=2, **fixed)
    step_digest = checksum(snapshot.payload.steps[1].model_dump(mode="json"))
    assert identity.model_dump(mode="json") == {
        **fixed,
        "plan_kind": "serial",
        "project_id": "p1",
        "environment": "SIT",
        "node_id": "n",
        "command_id": command_id,
        "fencing_token": fence,
        "actor_member_id": "qa",
        "command_plan_sha256": single_digest,
        "plan_sha256": serial_auth.plan_sha256,
        "step_number": 2,
        "step_sha256": step_digest,
    }
    replica = PostgresLeaseStore(dsn, execution_members=lambda: {"qa": {"p1": "operator"}})
    expected = dict(plan_sha256=serial_auth.plan_sha256, step_number=2, step_sha256=step_digest)
    assert replica.recheck_staged_serial_step("n", command_id, fence, **expected) == identity
    assert (
        replica.stage_serial_step_identity("n", command_id, fence, step_number=2, **fixed)
        == identity
    )
    assert checksum(snapshot.payload.steps[0].model_dump(mode="json")) == step_digest
    with pytest.raises(LeaseError, match="^EXECUTION_PLAN_INVALID$"):
        replica.stage_serial_step_identity("n", command_id, fence, step_number=1, **fixed)
    for change in (
        {"step_number": 1},
        {"step_sha256": "0" * 64},
        {"plan_sha256": single_digest},
    ):
        with pytest.raises(LeaseError, match="^EXECUTION_PLAN_INVALID$"):
            replica.recheck_staged_serial_step("n", command_id, fence, **(expected | change))
    for node, candidate in (("other", command_id), ("n", command_id + 1)):
        with pytest.raises(LeaseError, match="^RUNNER_COMMAND_NOT_FOUND$"):
            replica.recheck_staged_serial_step(node, candidate, fence, **expected)
    with psycopg.connect(dsn) as db:
        db.execute(
            "UPDATE serial_step_identities SET identity = identity || %s WHERE command_id = %s",
            (Jsonb({"step_sha256": "0" * 64}), command_id),
        )
    with pytest.raises(LeaseError, match="^EXECUTION_PLAN_INVALID$"):
        replica.recheck_staged_serial_step(
            "n", command_id, fence, **(expected | {"step_sha256": "0" * 64})
        )
    with psycopg.connect(dsn) as db:
        db.execute(
            "UPDATE serial_step_identities SET identity = %s WHERE command_id = %s",
            (Jsonb(identity.model_dump(mode="json")), command_id),
        )
        assert db.execute("SELECT count(*) FROM runner_commands").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM outbox_events").fetchone() == (1,)
    membership.replace_execution_approvals("p1", (single_approval,))
    with pytest.raises(LeaseError, match="^EXECUTION_NOT_APPROVED$"):
        replica.recheck_staged_serial_step("n", command_id, fence, **expected)
    membership.replace_execution_approvals("p1", (single_approval, serial_approval))
    assert replica.list_staged_plan_commands("n", include_published=True) == (original,)
    assert (
        replica.recheck_staged_plan_command(
            "n", command_id, fence, plan_sha256=single_digest, allow_published=True
        )
        == original
    )
    with pytest.raises(LeaseError, match="^EXECUTION_PLAN_INVALID$"):
        replica.recheck_staged_plan_command(
            "n", command_id, fence, plan_sha256=serial_auth.plan_sha256, allow_published=True
        )
    ledger.confirm_stopped(lease.key, fence)
    new_fence = reserve_formal(dsn, ledger, submission, attempt=2, rows=1).lease.fencing_token
    assert new_fence > fence
    for candidate in (fence, new_fence):
        with pytest.raises(LeaseError, match="^RUNNER_COMMAND_NOT_FOUND$"):
            replica.recheck_staged_serial_step("n", command_id, candidate, **expected)


def test_published_formal_staging_rolls_back_command_and_audit(scheduler_db, published_reservation):
    dsn = scheduler_db
    _, _, selection, _, membership, ledger = published_reservation
    submission = DatasetExecutionAdmissionRequest.model_validate(selection)
    token = reserve_formal(dsn, ledger, submission).lease.fencing_token
    with psycopg.connect(dsn) as db:
        db.execute(
            "ALTER TABLE outbox_events ADD CONSTRAINT test_complete_failure "
            "CHECK (completed_at IS NULL)"
        )
    with pytest.raises(psycopg.errors.CheckViolation, match="test_complete_failure"):
        ledger.deliver_runner_command()
    with psycopg.connect(dsn) as db:
        assert db.execute("SELECT count(*) FROM runner_commands").fetchone() == (0,)
        assert db.execute(
            "SELECT fencing_token, completed_at, outcome FROM outbox_events"
        ).fetchall() == [(token, None, None)]
        db.execute("ALTER TABLE outbox_events DROP CONSTRAINT test_complete_failure")
    assert [event.phase for event in membership.execution_audit("p1", 0).items] == ["reservation"]
    assert ledger.deliver_runner_command() == "delivered"
    assert [event.phase for event in membership.execution_audit("p1", 0).items] == [
        "reservation",
        "staging",
    ]


@pytest.mark.parametrize("change", ["approval", "plan"])
def test_published_formal_reservation_retry_rejects_changed_state(
    scheduler_db, published_reservation, change
):
    dsn = scheduler_db
    _, _, selection, _, membership, ledger = published_reservation
    submission = DatasetExecutionAdmissionRequest.model_validate(selection)
    token = reserve_formal(dsn, ledger, submission).lease.fencing_token
    if change == "approval":
        membership.replace_execution_approvals("p1", ())
        error = "EXECUTION_NOT_APPROVED"
    else:
        with psycopg.connect(dsn) as db:
            db.execute(
                "UPDATE dataset_execution_plans SET plan = plan #- '{snapshot,payload,publication}'"
            )
        error = "EXECUTION_PLAN_INVALID"
    with pytest.raises(LeaseError, match=error):
        reserve_formal(dsn, ledger, submission)
    with psycopg.connect(dsn) as db:
        for table in (
            "resource_leases",
            "dataset_allocations",
            "dataset_execution_plans",
            "outbox_events",
        ):
            assert db.execute(
                sql.SQL("SELECT fencing_token FROM {}").format(sql.Identifier(table))
            ).fetchall() == [(token,)]
        assert db.execute("SELECT count(*) FROM runner_commands").fetchone() == (0,)


@pytest.mark.parametrize("change", ["none", "approval", "role", "catalog", "plan"])
def test_formal_stage_rechecks_binding_and_keeps_replay_internal(scheduler_db, change):
    dsn = scheduler_db
    membership = PostgresProjectMembership(dsn)
    catalog = {"qa": {"p1": "operator"}}
    ledger = PostgresLeaseStore(dsn, execution_members=lambda: catalog)
    worker = PostgresLeaseStore(dsn, execution_members=lambda: catalog)
    worker.register_runner(RunnerRegistration(node_id="n", node_name="Node", agent_version="dev"))
    submission, approval = formal_submission(dsn)
    membership.replace_execution_approvals("p1", (approval,))
    lease = reserve_formal(dsn, ledger, submission).lease
    assert reserve_formal(dsn, ledger, submission).lease == lease
    assert PostgresLeaseStore(dsn).deliver_runner_command() == "empty"
    assert worker.deliver_next_event(lambda *_: pytest.fail("formal event leaked")) == "empty"
    if change == "approval":
        membership.replace_execution_approvals(
            "p1", (approval.model_copy(update={"target_origins": ("https://other.example",)}),)
        )
    elif change == "role":
        membership.change("p1", "admin", "qa", "operator", None)
    elif change == "catalog":
        catalog.clear()
    elif change == "plan":
        with psycopg.connect(dsn) as db:
            db.execute(
                "UPDATE dataset_execution_plans SET plan = jsonb_set(plan, '{schema_version}', '2')"
            )
    assert worker.deliver_runner_command() == ("delivered" if change == "none" else "discarded")
    assert worker.list_runner_commands("n") == ()
    commands = worker.list_staged_plan_commands("n")
    if change == "none":
        assert len(commands) == 1
        assert commands[0].submission == submission
        assert commands[0].lease.fencing_token == lease.fencing_token
        assert PostgresLeaseStore(dsn).list_staged_plan_commands("n") == commands
        with pytest.raises(LeaseError, match="RUNNER_COMMAND_NOT_FOUND"):
            worker.ack_runner_command("n", commands[0].command_id)
    else:
        assert commands == ()
    last = membership.execution_audit("p1", 0).items[-1]
    assert last.phase == "staging"
    assert last.fencing_token == lease.fencing_token
    assert (
        last.decision
        == {
            "none": "authorized",
            "approval": "execution_not_approved",
            "role": "permission_denied",
            "catalog": "permission_denied",
            "plan": "execution_plan_invalid",
        }[change]
    )


def test_formal_reservation_denial_and_transaction_rollback(scheduler_db):
    dsn = scheduler_db
    membership = PostgresProjectMembership(dsn)
    ledger = PostgresLeaseStore(dsn, execution_members=lambda: {"qa": {"p1": "operator"}})
    submission, approval = formal_submission(dsn)
    with pytest.raises(LeaseError, match="EXECUTION_NOT_APPROVED"):
        reserve_formal(dsn, ledger, submission)
    membership.replace_execution_approvals("p1", (approval,))
    membership.change("p1", "admin", "qa", "operator", None)
    with pytest.raises(LeaseError, match="PERMISSION_DENIED"):
        reserve_formal(dsn, ledger, submission)
    membership.change("p1", "admin", "qa", None, "operator")
    with psycopg.connect(dsn) as db:
        db.execute("ALTER TABLE project_execution_audit ADD CHECK (decision <> 'authorized')")
    with pytest.raises(psycopg.errors.CheckViolation):
        reserve_formal(dsn, ledger, submission)
    with psycopg.connect(dsn) as db:
        for table in (
            "scheduled_runs",
            "resource_leases",
            "dataset_allocations",
            "dataset_execution_plans",
            "outbox_events",
            "runner_commands",
        ):
            assert db.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
            ).fetchone() == (0,)
    assert [event.decision for event in membership.execution_audit("p1", 0).items] == [
        "execution_not_approved",
        "permission_denied",
    ]


def test_formal_conflict_and_stage_rolls_back_for_retry(scheduler_db, tmp_path):
    dsn = scheduler_db
    membership = PostgresProjectMembership(dsn)
    ledger = PostgresLeaseStore(dsn, execution_members=lambda: {"qa": {"p1": "operator"}})
    submission, approval = formal_submission(dsn)
    changed = DatasetExecutionAdmission.model_validate(
        {
            "environment": submission.environment,
            "plan": admission_plan(
                submission.plan.dataset.dataset_ref.model_dump(mode="json"), path="/other"
            ),
        }
    )
    changed_approval = ExecutionApproval(
        project_id="p1", **changed.plan.authorization("p1", changed.environment).model_dump()
    )
    source = tmp_path / "approvals.json"
    source.write_text(
        json.dumps([item.model_dump(mode="json") for item in (approval, changed_approval)])
    )
    subprocess.run(
        [sys.executable, "-m", "pts_platform.execution_approvals", "p1", str(source)],
        check=True,
    )

    lease = reserve_formal(dsn, ledger, submission).lease
    with pytest.raises(LeaseError, match="RESERVATION_CONFLICT"):
        reserve_formal(dsn, ledger, changed)
    with pytest.raises(LeaseError, match="RESERVATION_CONFLICT"):
        prepare_shard(dsn, submission.plan.dataset)
    with psycopg.connect(dsn) as db:
        db.execute(
            "ALTER TABLE runner_commands ADD CONSTRAINT test_command_failure CHECK (NOT formal)"
        )

    with pytest.raises(psycopg.errors.CheckViolation):
        ledger.deliver_runner_command()
    assert [event.phase for event in membership.execution_audit("p1", 0).items] == ["reservation"]
    assert ledger.deliver_runner_command() == "empty"
    with psycopg.connect(dsn) as db:
        assert db.execute(
            "SELECT completed_at, outcome FROM outbox_events WHERE fencing_token = %s",
            (lease.fencing_token,),
        ).fetchone() == (None, None)
        db.execute("ALTER TABLE runner_commands DROP CONSTRAINT test_command_failure")
        db.execute("UPDATE outbox_events SET available_at = clock_timestamp()")
        db.execute("INSERT INTO runner_nodes VALUES ('other', 'h', 10, 10, 10, 10, 10, 2)")

    for node in ("n", "other"):
        ledger.register_runner(
            RunnerRegistration(node_id=node, node_name=node, agent_version="dev")
        )
    assert ledger.deliver_runner_command() == "delivered"
    assert ledger.deliver_runner_command() == "empty"
    assert ledger.list_staged_plan_commands("other") == ()
    assert len(ledger.list_staged_plan_commands("n")) == 1
    with psycopg.connect(dsn) as db:
        db.execute("UPDATE resource_leases SET expires_at = clock_timestamp() - interval '1 sec'")
    assert ledger.list_staged_plan_commands("n") == ()
    assert [event.phase for event in membership.execution_audit("p1", 0).items] == [
        "reservation",
        "staging",
    ]


@pytest.mark.anyio
async def test_successful_admission_does_not_survive_revocation_at_reservation(
    scheduler_db, managed_replicas, monkeypatch, tmp_path
):
    dsn = scheduler_db
    submission, approval = formal_submission(dsn)
    configure_admission(monkeypatch, tmp_path, submission.plan.model_dump(mode="json"))
    membership = PostgresProjectMembership(dsn)
    membership.replace_execution_approvals("p1", (approval,))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_from_environment()), base_url="http://admission"
    ) as client:
        assert (
            await client.post(
                ADMISSION, headers=OPERATOR_AUTH, json=submission.model_dump(mode="json")
            )
        ).status_code == 204

    first, second = managed_replicas
    admin = bearer(ADMIN_TOKEN)
    assert (await first.delete(f"{MEMBERS}/qa", headers=admin)).status_code == 204
    ledger = PostgresLeaseStore(dsn, execution_members=lambda: {"qa": {"p1": "operator"}})
    with pytest.raises(LeaseError, match="PERMISSION_DENIED"):
        reserve_formal(dsn, ledger, submission)
    assert ledger.deliver_runner_command() == "empty"
    audit = (await second.get(EXECUTION_AUDIT, headers=admin)).json()
    assert [(event["phase"], event["decision"]) for event in audit["items"]] == [
        ("admission", "authorized"),
        ("reservation", "permission_denied"),
    ]
    assert all(event["fencing_token"] is None for event in audit["items"])


@pytest.mark.parametrize(
    "change", ["none", "approval", "role", "expired", "stopped", "plan", "audit_failure"]
)
def test_formal_connect_recheck_after_staging(scheduler_db, change):
    dsn = scheduler_db
    membership = PostgresProjectMembership(dsn)
    catalog = {"qa": {"p1": "operator"}}
    worker = PostgresLeaseStore(dsn, execution_members=lambda: catalog)
    gateway = PostgresLeaseStore(dsn, execution_members=lambda: catalog)
    submission, approval = formal_submission(dsn)
    membership.replace_execution_approvals("p1", (approval,))
    lease = reserve_formal(dsn, worker, submission).lease
    with psycopg.connect(dsn) as db:
        db.execute("INSERT INTO runner_nodes VALUES ('other', 'h', 10, 10, 10, 10, 10, 2)")
    for node in ("n", "other"):
        worker.register_runner(
            RunnerRegistration(node_id=node, node_name=node, agent_version="dev")
        )
    assert worker.deliver_runner_command() == "delivered"
    (command,) = worker.list_staged_plan_commands("n")
    assert gateway.list_runner_commands("n") == ()
    with pytest.raises(LeaseError, match="RUNNER_COMMAND_NOT_FOUND"):
        gateway.recheck_staged_plan_command("other", command.command_id, lease.fencing_token)
    with pytest.raises(LeaseError, match="RUNNER_COMMAND_NOT_FOUND"):
        gateway.recheck_staged_plan_command("n", command.command_id, lease.fencing_token + 1)

    if change == "approval":
        membership.replace_execution_approvals("p1", ())
    elif change == "role":
        membership.change("p1", "admin", "qa", "operator", None)
    elif change in {"expired", "stopped", "plan", "audit_failure"}:
        with psycopg.connect(dsn) as db:
            if change == "expired":
                db.execute(
                    "UPDATE resource_leases SET expires_at = clock_timestamp() - interval '1 sec'"
                )
            elif change == "stopped":
                db.execute("UPDATE resource_leases SET stop_requested = true")
            elif change == "plan":
                db.execute(
                    "UPDATE dataset_execution_plans SET plan = "
                    "jsonb_set(plan, '{schema_version}', '2')"
                )
            else:
                db.execute("ALTER TABLE project_execution_audit ADD CHECK (phase <> 'connection')")

    if change == "audit_failure":
        with pytest.raises(psycopg.errors.CheckViolation):
            gateway.recheck_staged_plan_command("n", command.command_id, lease.fencing_token)
    elif change == "none":
        assert (
            gateway.recheck_staged_plan_command("n", command.command_id, lease.fencing_token)
            == command
        )
    else:
        error = {
            "approval": "EXECUTION_NOT_APPROVED",
            "role": "PERMISSION_DENIED",
            "expired": "RUNNER_COMMAND_NOT_FOUND",
            "stopped": "RUNNER_COMMAND_NOT_FOUND",
            "plan": "EXECUTION_PLAN_INVALID",
        }[change]
        with pytest.raises(LeaseError, match=error):
            gateway.recheck_staged_plan_command("n", command.command_id, lease.fencing_token)
    audit = membership.execution_audit("p1", 0).items
    if change in {"expired", "stopped", "audit_failure"}:
        assert audit[-1].phase == "staging"
    else:
        assert audit[-1].phase == "connection"
        assert audit[-1].fencing_token == lease.fencing_token
        assert (
            audit[-1].decision
            == {
                "none": "authorized",
                "approval": "execution_not_approved",
                "role": "permission_denied",
                "plan": "execution_plan_invalid",
            }[change]
        )


def test_formal_transport_ack_is_separate_from_legacy_ack(scheduler_db):
    store = PostgresLeaseStore(scheduler_db, execution_members=lambda: {"qa": {"p1": "operator"}})
    submission, approval = formal_submission(scheduler_db)
    PostgresProjectMembership(scheduler_db).replace_execution_approvals("p1", (approval,))
    lease = reserve_formal(scheduler_db, store, submission).lease
    store.register_runner(RunnerRegistration(node_id="n", node_name="n", agent_version="dev"))
    assert store.deliver_runner_command() == "delivered"
    (command,) = store.list_staged_plan_commands("n")
    assert store.list_runner_commands("n") == ()
    with pytest.raises(LeaseError, match="RUNNER_COMMAND_NOT_FOUND"):
        store.ack_runner_command("n", command.command_id)
    store.ack_runner_command("n", command.command_id, formal=True)
    store.ack_runner_command("n", command.command_id, formal=True)
    assert store.list_staged_plan_commands("n") == ()
    with pytest.raises(LeaseError, match="RUNNER_COMMAND_NOT_FOUND"):
        store.recheck_staged_plan_command("n", command.command_id, lease.fencing_token)


@pytest.fixture(scope="module")
def formal_runner_binary(tmp_path_factory):
    go = os.getenv("PTS_TEST_GO")
    if not go:
        pytest.skip("PTS_TEST_GO is required for the formal mTLS deployment test")
    binary = tmp_path_factory.mktemp("formal-runner") / "runner.test"
    subprocess.run(
        [go, "test", "-c", "-o", str(binary), "."],
        cwd=ROOT / "poc/native-executor",
        check=True,
        timeout=120,
    )
    subprocess.run(
        [go, "build", "-o", str(binary.with_name("lease-supervisor")), "./cmd/lease-supervisor"],
        cwd=ROOT / "poc/native-executor",
        check=True,
        timeout=120,
    )
    return binary


@pytest.fixture(scope="module")
def published_mock_binary(formal_runner_binary):
    binary = formal_runner_binary.with_name("mock-http")
    subprocess.run(
        [os.environ["PTS_TEST_GO"], "build", "-o", str(binary), "./cmd/mock-http"],
        cwd=ROOT / "poc/mock-services/http",
        check=True,
        timeout=120,
    )
    return binary


@pytest.mark.parametrize(
    "case", ["success", "default", "wrong_origin", "two_rows", "secret", "revoked"]
)
def test_published_snapshot_follow_prepared_plans(
    scheduler_db, tmp_path, formal_runner_binary, published_mock_binary, monkeypatch, case
):
    import ssl
    from urllib.parse import urlsplit

    from pts_platform.engines.batch import fixture_wire_digest
    from pts_platform.runner_gateway import create_server
    from runner_deployment import eventually
    from runner_tls import certificates

    with subprocess.Popen([str(published_mock_binary)], stdout=subprocess.PIPE, text=True) as mock:
        try:
            mock_address = json.loads(mock.stdout.readline())["address"]
            endpoint = urlsplit(mock_address)
            assert endpoint.hostname == "127.0.0.1" and endpoint.port
            origin = f"http://published-mock.example.test:{endpoint.port}"
            target_origin = (
                f"http://wrong-mock.example.test:{endpoint.port}"
                if case == "wrong_origin"
                else origin
            )
            dsn = scheduler_db
            drafts = HttpDraftVersionStore(
                PostgresVersionRows(dsn, VersionTable.HTTP_DRAFT),
                PostgresVersionRows(dsn, VersionTable.HTTP_PUBLICATION),
            )
            draft = HttpRequestDraft.model_validate(
                {
                    "spec": {
                        "project_id": "p1",
                        "request_id": "orders",
                        "method": "POST",
                        "path": "/v1/verify/old-version",
                        "query": [{"name": "namespace", "value": "published-loopback"}],
                        "body_json": '{"account":"synthetic"}',
                    },
                    "config": {
                        "base_url": target_origin,
                        "headers": [{"name": "content-type", "value": "application/json"}]
                        + (
                            [
                                {
                                    "name": "Authorization",
                                    "value": {"secret_id": "synthetic", "version": 1},
                                }
                            ]
                            if case == "secret"
                            else []
                        ),
                    },
                }
            )
            saved = drafts.save("p1", "orders", 1, draft)
            publication = drafts.publish("p1", "orders", 1, saved.content_sha256)
            legacy, _ = formal_submission(dsn)
            submission = DatasetExecutionAdmissionRequest.model_validate(
                {
                    "environment": "SIT",
                    "plan": {
                        "publication": publication.model_dump(mode="json"),
                        "dataset": legacy.plan.dataset.model_dump(mode="json"),
                    },
                }
            )
            snapshot = drafts.snapshot_published("p1", "orders", 1, saved.content_sha256)
            digest = checksum(
                {
                    "schema_version": 1,
                    "snapshot": snapshot.model_dump(mode="json"),
                    "dataset": submission.plan.dataset.model_dump(mode="json"),
                }
            )
            membership = PostgresProjectMembership(dsn)
            membership.replace_execution_approvals(
                "p1",
                (
                    ExecutionApproval(
                        project_id="p1",
                        environment="SIT",
                        plan_sha256=digest,
                        target_origins=(target_origin,),
                    ),
                ),
            )
            store = PostgresLeaseStore(dsn, execution_members=lambda: {"qa": {"p1": "operator"}})
            lease = reserve_formal(
                dsn, store, submission, rows=2 if case == "two_rows" else 1
            ).lease
            assert store.deliver_runner_command() == "delivered"
            store.register_runner(
                RunnerRegistration(node_id="n", node_name="n", agent_version="test")
            )
            (staged,) = store.list_staged_plan_commands("n", include_published=True)

            later = draft.model_dump(mode="json")
            later["spec"]["path"] = "/v1/verify/new-version"
            updated = drafts.save("p1", "orders", 2, HttpRequestDraft.model_validate(later))
            drafts.publish("p1", "orders", 2, updated.content_sha256)
            PostgresDatasetVersionStore(dsn).upload(
                "p1",
                DatasetDefinition(
                    project_id="p1",
                    dataset_id="orders",
                    version=2,
                    format="csv",
                    columns=[{"name": "account"}],
                ),
                b"account\nnew\n",
            )

            if case == "revoked":
                recheck = store.recheck_staged_plan_command

                def revoke_on_connection(*args, **kwargs):
                    membership.replace_execution_approvals("p1", ())
                    return recheck(*args, **kwargs)

                monkeypatch.setattr(store, "recheck_staged_plan_command", revoke_on_connection)

            ca, _, pairs = certificates(tmp_path)
            server, port = create_server(
                store,
                "127.0.0.1:0",
                server_key=pairs["server"][0],
                server_chain=pairs["server"][1],
                runner_ca=ca,
                certificate_nodes={
                    hashlib.sha256(
                        ssl.PEM_cert_to_DER_cert(pairs["n1"][1].decode())
                    ).hexdigest(): "n",
                },
                formal_enabled=True,
                published_snapshot_test_nodes={"n"},
            )
            mode = case if case in {"success", "default", "revoked"} else "invalid"
            config = tmp_path / "published.json"
            config.write_text(
                json.dumps(
                    {
                        "Gateway": f"127.0.0.1:{port}",
                        "ServerCA": str(tmp_path / "gateway-ca.pem"),
                        "Certificate": str(tmp_path / "n1.pem"),
                        "Key": str(tmp_path / "n1.key"),
                        "Root": str(tmp_path / "work"),
                        "Origin": origin,
                        "Endpoint": endpoint.netloc,
                        "Result": f"published_{mode}",
                        "Python": sys.executable,
                        "PublishedCommand": staged.command_id,
                        "PublishedFence": lease.fencing_token,
                    }
                )
            )

            def receipt_and_stop():
                with psycopg.connect(dsn) as db:
                    receipt = db.execute(
                        "SELECT acknowledged_at IS NOT NULL FROM runner_commands "
                        "WHERE event_id = %s AND formal",
                        (staged.command_id,),
                    ).fetchone()
                    stop = db.execute(
                        "SELECT status, dataset_exhaustion FROM resource_leases "
                        "WHERE fencing_token = %s",
                        (lease.fencing_token,),
                    ).fetchone()
                return receipt, stop

            with httpx.Client(base_url=mock_address, timeout=2, trust_env=False) as client:
                expected_request = fixture_wire_digest(
                    {
                        "method": "POST",
                        "url": origin + "/v1/verify/old-version?namespace=published-loopback",
                        "headers": {"content-type": "application/json"},
                        "body": '{"account":"synthetic"}',
                    }
                )
                client.post(
                    "/__admin/expect?namespace=published-loopback",
                    json={"digests": [expected_request]},
                ).raise_for_status()
                server.start()
                try:
                    with subprocess.Popen(
                        [str(formal_runner_binary), "-test.run=^TestFormalPlanDeploymentRunner$"],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        env={
                            **os.environ,
                            "PTS_TEST_FORMAL_PLAN_RUNNER": str(config),
                            "PTS_RUNNER_DATASET_DSN": dsn,
                        },
                    ) as runner:
                        try:
                            if mode in {"success", "revoked"}:
                                expected_stop = (
                                    "stopped",
                                    "stop_run" if case == "success" else None,
                                )

                                def completed():
                                    if runner.poll() is not None:
                                        pytest.fail(runner.communicate()[0])
                                    return receipt_and_stop() == ((True,), expected_stop)

                                eventually(
                                    "published workload ACK and stop evidence", completed, timeout=8
                                )
                                output, _ = runner.communicate(input="\n", timeout=5)
                            else:
                                runner.wait(timeout=8)
                                output, _ = runner.communicate()
                            assert runner.returncode == 0, output
                        finally:
                            if runner.poll() is None:
                                runner.kill()
                finally:
                    server.stop(0).wait(timeout=3)

                count = int(case == "success")
                verification = client.get("/__admin/verification?namespace=published-loopback")
                verification.raise_for_status()
                assert verification.json() == {"received": count, "matched": count, "mismatched": 0}
                stats = client.get("/__admin/stats?namespace=published-loopback")
                stats.raise_for_status()
                observed = stats.json()
                assert observed["received"] == observed["completed"] == count
                assert observed["failed"] == observed["tls"]["business_requests"] == 0
                if mode in {"default", "invalid"}:
                    assert receipt_and_stop() == ((False,), ("active", None))
                decisions = {"success": ["authorized"], "revoked": ["execution_not_approved"]}
                assert [
                    (item.decision, item.plan_sha256, item.fencing_token)
                    for item in membership.execution_audit("p1", 0).items
                    if item.phase == "connection"
                ] == [
                    (decision, digest, lease.fencing_token) for decision in decisions.get(case, [])
                ]
                print(
                    f"published loopback {case}: {verification.json()}, {stats.json()}, "
                    f"{receipt_and_stop()}"
                )
        finally:
            mock.terminate()


@pytest.mark.parametrize(
    "result",
    [
        "allowed",
        "revoked",
        "endpoint",
        "redirect",
        "revoked_between",
        "rendered",
        "lifecycle",
        "stop_pending",
        "workload_failure",
        "deadline",
        "paused_deadline",
        "paused_disconnect",
        "disconnect",
        "restart",
    ],
)
def test_formal_runner_mtls_and_loopback(scheduler_db, tmp_path, formal_runner_binary, result):
    import ssl
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Thread

    import grpc
    from google.protobuf.empty_pb2 import Empty
    from pts_platform.runner_gateway import create_server
    from pts_platform.runner_proto import runner_pb2 as wire
    from pts_platform.runner_proto.runner_pb2_grpc import RunnerGatewayStub
    from runner_deployment import eventually, process_active
    from runner_tls import certificates

    hits = []
    socket_closed = Event()
    closed_at = []
    paused = result in {"paused_deadline", "paused_disconnect"}
    stalled = paused or result in {"stop_pending", "deadline", "disconnect", "restart"}
    managed = stalled or result in {"lifecycle", "workload_failure"}
    rendered = managed or result == "rendered"

    class Target(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["content-length"]))
            hits.append((self.path, dict(json.loads(body)), self.headers["x-account"]))
            if stalled:
                self.connection.settimeout(12)
                try:
                    if self.connection.recv(1) == b"":
                        closed_at.append(time.time())
                        socket_closed.set()
                except TimeoutError:
                    pass
                return
            self.send_response(500 if result == "workload_failure" else 204)
            self.end_headers()

        def do_GET(self):
            hits.append(self.path)
            if result == "revoked_between":
                membership.replace_execution_approvals("p1", ())
            if result == "redirect" and self.path == "/orders":
                self.send_response(302)
                self.send_header("Location", "/followed")
            else:
                self.send_response(204)
            self.end_headers()

    target = ThreadingHTTPServer(("127.0.0.1", 0), Target)
    thread = Thread(target=target.serve_forever, daemon=True)
    thread.start()
    ca, root, pairs = certificates(tmp_path)
    catalog = {"qa": {"p1": "operator"}}
    store = PostgresLeaseStore(scheduler_db, execution_members=lambda: catalog)
    membership = PostgresProjectMembership(scheduler_db)

    def start_gateway(address):
        return create_server(
            PostgresLeaseStore(scheduler_db, execution_members=lambda: catalog),
            address,
            server_key=pairs["server"][0],
            server_chain=pairs["server"][1],
            runner_ca=ca,
            certificate_nodes={
                hashlib.sha256(ssl.PEM_cert_to_DER_cert(pairs[cert][1].decode())).hexdigest(): node
                for cert, node in (("n1", "n"), ("n2", "peer"))
            },
            formal_enabled=True,
        )

    server, port = start_gateway("127.0.0.1:0")
    server.start()

    def stub_channel(cert):
        return grpc.secure_channel(
            f"localhost:{port}", grpc.ssl_channel_credentials(root, *pairs[cert])
        )

    try:
        origin = f"http://shop.example:{target.server_port}"
        submission, approval = formal_submission(scheduler_db, url=origin, render=rendered)
        membership.replace_execution_approvals("p1", (approval,))
        if rendered:
            prepare_shard(scheduler_db, submission.plan.dataset, shard="already-allocated")
            PostgresDatasetVersionStore(scheduler_db).upload(
                "p1",
                DatasetDefinition(
                    project_id="p1",
                    dataset_id="orders",
                    version=2,
                    format="csv",
                    columns=[{"name": "account"}],
                ),
                b"account\nnew-alpha\nnew-bravo\n",
            )
        lease = reserve_formal(scheduler_db, store, submission).lease
        if paused or result == "deadline":
            with psycopg.connect(scheduler_db) as db:
                deadline = (
                    db.execute(
                        "UPDATE resource_leases SET expires_at = "
                        "clock_timestamp() + interval '4 sec' "
                        "WHERE fencing_token = %s RETURNING expires_at",
                        (lease.fencing_token,),
                    )
                    .fetchone()[0]
                    .timestamp()
                )
        assert store.deliver_runner_command() == "delivered"
        if rendered:
            assert store.deliver_runner_command() == "delivered"
        with psycopg.connect(scheduler_db) as db:
            db.execute("INSERT INTO runner_nodes VALUES ('peer', 'h', 10, 10, 10, 10, 10, 2)")
        with stub_channel("n1") as connection, stub_channel("n2") as peer_connection:
            stub = RunnerGatewayStub(connection)
            peer = RunnerGatewayStub(peer_connection)
            for client, node in [(stub, "n"), (peer, "peer")]:
                client.Register(
                    wire.RegisterRequest(node_id=node, node_name=node, agent_version="1")
                )
            (command,) = store.list_staged_plan_commands("n")
            rpc_request = wire.AuthorizeConnectionRequest(
                command_id=command.command_id,
                fencing_token=lease.fencing_token,
                plan_sha256=approval.plan_sha256,
            )
            if result == "allowed":
                legacy = stub.Connect(iter([wire.RunnerEvent(ready=Empty())]), timeout=0.3)
                with pytest.raises(grpc.RpcError) as exc:
                    next(legacy)
                assert exc.value.code() == grpc.StatusCode.DEADLINE_EXCEEDED
                for client, token in ((peer, lease.fencing_token), (stub, lease.fencing_token + 1)):
                    invalid = wire.AuthorizeConnectionRequest()
                    invalid.CopyFrom(rpc_request)
                    invalid.fencing_token = token
                    with pytest.raises(grpc.RpcError) as exc:
                        client.AuthorizeConnection(invalid, timeout=3)
                    assert exc.value.code() == grpc.StatusCode.NOT_FOUND
                invalid.CopyFrom(rpc_request)
                invalid.plan_sha256 = "0" * 64
                with pytest.raises(grpc.RpcError) as exc:
                    stub.AuthorizeConnection(invalid, timeout=3)
                assert exc.value.code() == grpc.StatusCode.FAILED_PRECONDITION
            if result == "revoked":
                membership.replace_execution_approvals("p1", ())

            config = tmp_path / "formal.json"
            session_ended = config.with_name(config.name + ".session-ended")
            allowed_ip = "127.0.0.2" if result == "endpoint" else "127.0.0.1"
            config.write_text(
                json.dumps(
                    {
                        "Gateway": f"127.0.0.1:{port}",
                        "ServerCA": str(tmp_path / "gateway-ca.pem"),
                        "Certificate": str(tmp_path / "n1.pem"),
                        "Key": str(tmp_path / "n1.key"),
                        "Root": str(tmp_path / "work"),
                        "Origin": origin,
                        "Endpoint": f"{allowed_ip}:{target.server_port}",
                        "Result": result,
                        "Python": sys.executable,
                    }
                )
            )

            def start_runner():
                return subprocess.Popen(
                    [str(formal_runner_binary), "-test.run=^TestFormalPlanDeploymentRunner$"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    env={
                        **os.environ,
                        "PTS_TEST_FORMAL_PLAN_RUNNER": str(config),
                        "PTS_RUNNER_DATASET_DSN": scheduler_db,
                    },
                )

            with start_runner() as runner:

                def receipt_recorded():
                    with psycopg.connect(scheduler_db) as db:
                        return db.execute(
                            "SELECT acknowledged_at IS NOT NULL FROM runner_commands "
                            "WHERE event_id = %s AND formal",
                            (command.command_id,),
                        ).fetchone()[0]

                def acked():
                    if runner.poll() is not None:
                        pytest.fail(runner.communicate()[0])
                    return (
                        receipt_recorded() if managed else not store.list_staged_plan_commands("n")
                    )

                def lease_open():
                    return any(
                        item.fencing_token == lease.fencing_token
                        for item in store.reconcile_runner("n")
                    )

                def confirmed():
                    if runner.poll() is not None and runner.returncode:
                        pytest.fail(runner.communicate()[0])
                    return not lease_open()

                try:
                    if stalled:
                        eventually("in-flight HTTP request", lambda: bool(hits), timeout=8)
                        assert store.list_staged_plan_commands("n")
                    if paused:
                        runner.send_signal(signal.SIGSTOP)
                        try:
                            stopped = eventually(
                                "Runner did not enter SIGSTOP",
                                lambda: os.waitid(os.P_PID, runner.pid, os.WSTOPPED | os.WNOHANG),
                            )
                            assert stopped.si_status == signal.SIGSTOP
                            table = subprocess.check_output(
                                ["ps", "-A", "-o", "pid=,ppid=,pgid="], text=True
                            )
                            processes = [tuple(map(int, row.split())) for row in table.splitlines()]
                            (group,) = [
                                g for pid, ppid, g in processes if ppid == runner.pid and pid == g
                            ]
                            members = [pid for pid, _, g in processes if g == group]
                            assert len(members) >= 2 and all(map(process_active, members))
                            if result == "paused_disconnect":
                                assert server.stop(0).wait(timeout=3), "Gateway did not stop"
                                with pytest.raises(grpc.RpcError) as exc:
                                    stub.ListOpenLeases(wire.ListOpenLeasesRequest(), timeout=1)
                                assert exc.value.code() == grpc.StatusCode.UNAVAILABLE
                            assert time.time() < deadline
                            assert socket_closed.wait(max(0, deadline + 0.5 - time.time())), (
                                "Mock connection remained open beyond TTL with Runner paused"
                            )
                            lag = closed_at[0] - deadline
                            assert 0 <= lag <= 0.5
                            eventually(
                                "formal workload group survived deadline",
                                lambda: not any(map(process_active, members)),
                                timeout=max(0.001, deadline + 0.5 - time.time()),
                            )
                            assert lease_open() and not receipt_recorded()
                            if result == "paused_disconnect":
                                with pytest.raises(LeaseError, match="SHARD_BUSY"):
                                    reserve_formal(scheduler_db, store, submission, attempt=2)
                            print(
                                f"paused Runner: Mock EOF at TTL +{lag:.3f}s; group {group} stopped"
                            )
                        finally:
                            runner.send_signal(signal.SIGCONT)
                    if result == "stop_pending":
                        with psycopg.connect(scheduler_db) as db:
                            db.execute(
                                "UPDATE resource_leases SET stop_requested = true "
                                "WHERE fencing_token = %s",
                                (lease.fencing_token,),
                            )
                    if result in {"disconnect", "paused_disconnect"}:
                        if result == "disconnect":
                            server.stop(0).wait(timeout=3)
                        else:
                            eventually(
                                "original control session returned with Gateway offline",
                                session_ended.is_file,
                                timeout=4,
                            )
                            assert lease_open() and not receipt_recorded()
                        server, _ = start_gateway(f"127.0.0.1:{port}")
                        server.start()
                    if result == "restart":
                        runner.kill()
                        runner.wait(timeout=3)
                        assert not store.reap_next_dataset_lease()
                        with start_runner() as restarted:
                            try:
                                eventually("replay skipped", receipt_recorded, timeout=5)
                                assert lease_open()
                                output, _ = restarted.communicate(input="\n", timeout=8)
                                assert restarted.returncode == 0, output
                            finally:
                                if restarted.poll() is None:
                                    restarted.kill()
                        with psycopg.connect(scheduler_db) as db:
                            db.execute(
                                "UPDATE resource_leases SET expires_at = "
                                "clock_timestamp() - interval '6 sec' WHERE fencing_token = %s",
                                (lease.fencing_token,),
                            )
                        assert store.reap_next_dataset_lease()
                    elif managed:
                        eventually(
                            "formal stop confirmation",
                            confirmed,
                            timeout=6,
                        )
                        with psycopg.connect(scheduler_db) as db:
                            assert db.execute(
                                "SELECT dataset_exhaustion FROM resource_leases "
                                "WHERE fencing_token = %s",
                                (lease.fencing_token,),
                            ).fetchone() == (("stop_chain" if result == "lifecycle" else None),)
                    if result != "restart":
                        if not paused and result not in {"deadline", "disconnect"}:
                            eventually("formal command ACK", acked, timeout=10)
                        output, _ = runner.communicate(input="\n", timeout=8)
                        assert runner.returncode == 0, output
                finally:
                    if runner.poll() is None:
                        runner.kill()

            if stalled:
                assert socket_closed.wait(2)
            with pytest.raises(grpc.RpcError) as exc:
                stub.AuthorizeConnection(rpc_request, timeout=3, wait_for_ready=True)
            assert exc.value.code() == grpc.StatusCode.NOT_FOUND
            if result == "paused_disconnect":
                assert store.get(lease.key).status == "stopped"
                successor = reserve_formal(scheduler_db, store, submission, attempt=2).lease
                assert successor.fencing_token > lease.fencing_token
                old_stop = wire.ConfirmStoppedRequest(
                    key=wire.LeaseKey(project_id="p1", run_id="r", shard_id="s1", attempt=1),
                    fencing_token=lease.fencing_token,
                )
                stub.ConfirmStopped(old_stop, timeout=3)
                old_stop.key.attempt = successor.key.attempt
                with pytest.raises(grpc.RpcError) as exc:
                    stub.ConfirmStopped(old_stop, timeout=3)
                assert exc.value.code() == grpc.StatusCode.FAILED_PRECONDITION
                assert exc.value.details() == "STALE_FENCE"
                open_leases = stub.ListOpenLeases(wire.ListOpenLeasesRequest(), timeout=3).leases
                (open_lease,) = [
                    item for item in open_leases if item.key.shard_id == lease.key.shard_id
                ]
                assert open_lease.key == old_stop.key
                assert open_lease.fencing_token == successor.fencing_token
                with psycopg.connect(scheduler_db) as db:
                    assert db.execute(
                        "SELECT count(*) FROM outbox_events "
                        "WHERE event_type = 'closed' AND fencing_token = %s",
                        (lease.fencing_token,),
                    ).fetchone() == (1,)
        if rendered:
            assert (
                hits
                == [
                    ("/orders/old%2Falpha?a=old%2Falpha", {"account": "old/alpha"}, "old/alpha"),
                    ("/orders/old%20bravo?a=old+bravo", {"account": "old bravo"}, "old bravo"),
                ][: 1 if stalled or result == "workload_failure" else 2]
            )
        else:
            assert hits == (
                ["/orders"] if result in {"allowed", "redirect", "revoked_between"} else []
            )
        decisions = {
            "allowed": ["execution_plan_invalid", "authorized"],
            "revoked": ["execution_not_approved"],
            "endpoint": [],
            "redirect": ["authorized"],
            "revoked_between": ["authorized", "execution_not_approved"],
            "rendered": ["authorized", "authorized"],
            "lifecycle": ["authorized", "authorized"],
            "stop_pending": ["authorized"],
            "workload_failure": ["authorized"],
            "deadline": ["authorized"],
            "paused_deadline": ["authorized"],
            "paused_disconnect": ["authorized"],
            "disconnect": ["authorized"],
            "restart": ["authorized"],
        }
        assert [
            event.decision
            for event in membership.execution_audit("p1", 0).items
            if event.phase == "connection"
        ] == decisions[result]
    finally:
        target.shutdown()
        target.server_close()
        thread.join(timeout=2)
        server.stop(0).wait(timeout=3)


@pytest.mark.parametrize(
    ("case", "code"),
    [
        ("delivery", None),
        ("legacy_formal_delivery", None),
        ("legacy", "DEADLINE_EXCEEDED"),
        ("formal_only", "DEADLINE_EXCEEDED"),
        ("published_only", "DEADLINE_EXCEEDED"),
        ("unknown_capability", "DEADLINE_EXCEEDED"),
        ("disabled", "DEADLINE_EXCEEDED"),
        ("outside_test_nodes", "DEADLINE_EXCEEDED"),
        ("different_test_node", "DEADLINE_EXCEEDED"),
        ("peer", "DEADLINE_EXCEEDED"),
        ("unmapped", "UNAUTHENTICATED"),
        ("unregistered", "FAILED_PRECONDITION"),
        ("expired", "DEADLINE_EXCEEDED"),
        ("stopping", "DEADLINE_EXCEEDED"),
        ("role_revoked", "PERMISSION_DENIED"),
        ("approval_revoked", "PERMISSION_DENIED"),
        ("wrong_origin", "PERMISSION_DENIED"),
        ("different_version_approved", "PERMISSION_DENIED"),
        ("tampered_digest", "FAILED_PRECONDITION"),
        ("tampered_snapshot", "FAILED_PRECONDITION"),
        ("tampered_publication", "FAILED_PRECONDITION"),
    ],
)
def test_published_snapshot_mtls_delivery(
    scheduler_db, published_reservation, tmp_path, case, code
):
    import ssl
    from queue import Queue

    import grpc
    from google.protobuf.empty_pb2 import Empty
    from pts_platform.runner_gateway import create_server
    from pts_platform.runner_proto import runner_pb2 as wire
    from pts_platform.runner_proto.runner_pb2_grpc import RunnerGatewayStub
    from runner_deployment import eventually
    from runner_tls import certificates

    dsn = scheduler_db
    drafts, draft, selection, plan, membership, store = published_reservation
    ca, root, pairs = certificates(tmp_path)
    with psycopg.connect(dsn) as db:
        db.execute("INSERT INTO runner_nodes VALUES ('peer', 'h', 10, 10, 10, 10, 10, 2)")
    for node in ("n", "peer"):
        if node != "n" or case != "unregistered":
            store.register_runner(
                RunnerRegistration(node_id=node, node_name=node, agent_version="1")
            )
    if case == "legacy_formal_delivery":
        submission, approval = formal_submission(dsn)
        membership.replace_execution_approvals("p1", (approval,))
    else:
        submission = DatasetExecutionAdmissionRequest.model_validate(selection)
    lease = reserve_formal(dsn, store, submission).lease
    assert store.deliver_runner_command() == "delivered"
    if case == "delivery":
        (staged,) = store.list_staged_plan_commands("n", include_published=True)

    saved = drafts.save("p1", "orders", 2, draft)
    drafts.publish("p1", "orders", 2, saved.content_sha256)
    if case == "role_revoked":
        membership.change("p1", "admin", "qa", "operator", None)
    if case == "approval_revoked":
        membership.replace_execution_approvals("p1", ())
    if case in {"wrong_origin", "different_version_approved"}:
        next_snapshot = drafts.snapshot_published("p1", "orders", 2, saved.content_sha256)
        next_plan = {**plan, "snapshot": next_snapshot.model_dump(mode="json")}
        membership.replace_execution_approvals(
            "p1",
            (
                ExecutionApproval(
                    project_id="p1",
                    environment="SIT",
                    plan_sha256=checksum(plan if case == "wrong_origin" else next_plan),
                    target_origins=(
                        "https://elsewhere.example"
                        if case == "wrong_origin"
                        else "https://shop.example",
                    ),
                ),
            ),
        )
    with psycopg.connect(dsn) as db:
        if case == "expired":
            db.execute("UPDATE resource_leases SET expires_at = clock_timestamp()")
        if case == "stopping":
            db.execute("UPDATE resource_leases SET stop_requested = true")
        if case == "tampered_digest":
            db.execute("UPDATE dataset_execution_plans SET plan_sha256 = %s", ("0" * 64,))
        if case == "tampered_snapshot":
            db.execute(
                "UPDATE dataset_execution_plans "
                "SET plan = jsonb_set(plan, '{snapshot,digest}', %s)",
                (Jsonb("0" * 64),),
            )
        if case == "tampered_publication":
            db.execute(
                "UPDATE dataset_execution_plans "
                "SET plan = jsonb_set(plan, '{snapshot,payload,publication,version}', '2')"
            )

    options = {}
    if case != "outside_test_nodes":
        options["published_snapshot_test_nodes"] = (
            {"peer"} if case == "different_test_node" else {"n", "peer"}
        )
    server, port = create_server(
        store,
        "127.0.0.1:0",
        server_key=pairs["server"][0],
        server_chain=pairs["server"][1],
        runner_ca=ca,
        certificate_nodes={
            hashlib.sha256(ssl.PEM_cert_to_DER_cert(pairs[cert][1].decode())).hexdigest(): node
            for cert, node in (("n1", "n"), ("n2", "peer"))
        },
        formal_enabled=case != "disabled",
        **options,
    )
    server.start()
    cert = {"peer": "n2", "unmapped": "unknown"}.get(case, "n1")
    formal = wire.RUNNER_CAPABILITY_FORMAL_PLAN_V1
    published = wire.RUNNER_CAPABILITY_PUBLISHED_SNAPSHOT_V1
    assert published == 4
    capabilities = {
        "legacy": [],
        "formal_only": [formal],
        "legacy_formal_delivery": [formal],
        "published_only": [published],
        "unknown_capability": [formal, 127],
    }.get(case, [formal, published])
    ready = wire.RunnerEvent(ready=Empty(), capabilities=capabilities)
    try:
        with grpc.secure_channel(
            f"localhost:{port}", grpc.ssl_channel_credentials(root, *pairs[cert])
        ) as channel:
            stub = RunnerGatewayStub(channel)
            grpc.channel_ready_future(channel).result(timeout=3)
            if code is not None:
                stream = stub.Connect(
                    iter([ready]), timeout=0.5 if code == "DEADLINE_EXCEEDED" else 3
                )
                with pytest.raises(grpc.RpcError) as rejected:
                    next(stream)
                assert rejected.value.code() == grpc.StatusCode[code]
                return

            first = stub.Connect(iter([ready]), timeout=3)
            command = next(first)
            first.cancel()
            request = wire.AuthorizeConnectionRequest(
                command_id=command.command_id,
                fencing_token=command.lease.fencing_token,
                plan_sha256=command.formal_plan.plan_sha256,
            )
            if case == "legacy_formal_delivery":
                assert command.formal_plan.plan_sha256 == approval.plan_sha256
                assert json.loads(
                    command.formal_plan.snapshot_json
                ) == submission.plan.snapshot.model_dump(mode="json")
                stub.AuthorizeConnection(request, timeout=3)
                return

            assert command.notice_type == wire.LEASE_NOTICE_TYPE_RESERVED
            assert command.command_id == staged.command_id
            assert command.lease.fencing_token == lease.fencing_token
            assert command.lease.key.project_id == "p1"
            assert command.formal_plan.target_origin == "https://shop.example"
            assert command.formal_plan.plan_sha256 == checksum(plan)
            assert json.loads(command.formal_plan.snapshot_json) == plan["snapshot"]
            assert command.dataset_input.ref == wire.DatasetReference(
                **staged.dataset_input.allocation.dataset_ref.model_dump()
            )
            assert command.dataset_input.start_row == staged.dataset_input.allocation.start_row
            assert command.dataset_input.end_row == staged.dataset_input.allocation.end_row
            assert command.dataset_input.read_policy.mode == staged.dataset_input.read_policy.mode
            assert command.dataset_input.read_policy.order == staged.dataset_input.read_policy.order
            assert (
                command.dataset_input.read_policy.exhaustion
                == staged.dataset_input.read_policy.exhaustion
            )
            stub.AuthorizeConnection(request, timeout=3)

            wrong_receipt = wire.RunnerEvent(ack_command_id=command.command_id + 1)
            wrong_ack_stream = stub.Connect(iter([ready, wrong_receipt]), timeout=3)
            assert next(wrong_ack_stream) == command
            with pytest.raises(grpc.RpcError) as rejected:
                next(wrong_ack_stream)
            assert rejected.value.details() == "RUNNER_COMMAND_ACK_MISMATCH"

            events = Queue()
            events.put(ready)
            replay = stub.Connect(iter(events.get, None), timeout=3)
            try:
                assert next(replay) == command
                events.put(wire.RunnerEvent(ack_command_id=command.command_id))
                eventually(
                    "published delivery ACK",
                    lambda: not store.list_staged_plan_commands("n", include_published=True),
                )
                assert store.reconcile_runner("n")[0].fencing_token == lease.fencing_token
            finally:
                events.put(None)
                replay.cancel()
    finally:
        server.stop(0).wait()


@pytest.mark.parametrize(
    ("case", "status", "details", "decision"),
    [
        ("wrong_digest", "FAILED_PRECONDITION", "EXECUTION_PLAN_INVALID", "execution_plan_invalid"),
        ("revoked_role", "PERMISSION_DENIED", "PERMISSION_DENIED", "permission_denied"),
        (
            "revoked_approval",
            "PERMISSION_DENIED",
            "EXECUTION_NOT_APPROVED",
            "execution_not_approved",
        ),
        ("wrong_origin", "PERMISSION_DENIED", "EXECUTION_NOT_APPROVED", "execution_not_approved"),
        (
            "wrong_environment",
            "PERMISSION_DENIED",
            "EXECUTION_NOT_APPROVED",
            "execution_not_approved",
        ),
        (
            "new_version_only",
            "PERMISSION_DENIED",
            "EXECUTION_NOT_APPROVED",
            "execution_not_approved",
        ),
        (
            "snapshot_digest",
            "FAILED_PRECONDITION",
            "EXECUTION_PLAN_INVALID",
            "execution_plan_invalid",
        ),
        (
            "missing_publication",
            "FAILED_PRECONDITION",
            "EXECUTION_PLAN_INVALID",
            "execution_plan_invalid",
        ),
        ("audit_error", "UNAVAILABLE", "LEASE_STORE_UNAVAILABLE", None),
        ("catalog_unavailable", "UNAVAILABLE", "MEMBER_CATALOG_UNAVAILABLE", None),
        ("unexpected_error", "INTERNAL", "CONNECTION_AUTHORIZATION_FAILED", None),
        ("disabled", "PERMISSION_DENIED", "FORMAL_PLAN_DISABLED", None),
        ("no_test_nodes", "NOT_FOUND", "RUNNER_COMMAND_NOT_FOUND", None),
        ("other_test_node", "NOT_FOUND", "RUNNER_COMMAND_NOT_FOUND", None),
        ("peer", "NOT_FOUND", "RUNNER_COMMAND_NOT_FOUND", None),
        ("unmapped", "UNAUTHENTICATED", "RUNNER_CERTIFICATE_NOT_MAPPED", None),
        ("bad_digest", "INVALID_ARGUMENT", "INVALID_CONNECTION_AUTHORIZATION", None),
        ("wrong_token", "NOT_FOUND", "RUNNER_COMMAND_NOT_FOUND", None),
        ("wrong_command", "NOT_FOUND", "RUNNER_COMMAND_NOT_FOUND", None),
        ("expired", "NOT_FOUND", "RUNNER_COMMAND_NOT_FOUND", None),
        ("stopping", "NOT_FOUND", "RUNNER_COMMAND_NOT_FOUND", None),
        ("acknowledged", "NOT_FOUND", "RUNNER_COMMAND_NOT_FOUND", None),
        ("superseded", "NOT_FOUND", "RUNNER_COMMAND_NOT_FOUND", None),
        (
            "allowed_then_revoked",
            "PERMISSION_DENIED",
            "EXECUTION_NOT_APPROVED",
            "execution_not_approved",
        ),
    ],
)
def test_published_connection_authorization(
    scheduler_db, published_reservation, tmp_path, case, status, details, decision
):
    import ssl

    import grpc
    from pts_platform.runner_gateway import create_server
    from pts_platform.runner_proto import runner_pb2 as wire
    from pts_platform.runner_proto.runner_pb2_grpc import RunnerGatewayStub
    from runner_tls import certificates

    dsn = scheduler_db
    drafts, draft, selection, plan, membership, store = published_reservation
    with psycopg.connect(dsn) as db:
        db.execute("INSERT INTO runner_nodes VALUES ('peer', 'h', 10, 10, 10, 10, 10, 2)")
    for node in ("n", "peer"):
        store.register_runner(RunnerRegistration(node_id=node, node_name=node, agent_version="1"))
    submission = DatasetExecutionAdmissionRequest.model_validate(selection)
    lease = reserve_formal(dsn, store, submission).lease
    assert store.deliver_runner_command() == "delivered"
    (command,) = store.list_staged_plan_commands("n", include_published=True)
    digest = checksum(plan)

    if case == "revoked_role":
        membership.change("p1", "admin", "qa", "operator", None)
    elif case == "revoked_approval":
        membership.replace_execution_approvals("p1", ())
    elif case in {"wrong_origin", "wrong_environment", "new_version_only", "allowed_then_revoked"}:
        saved = drafts.save("p1", "orders", 2, draft)
        drafts.publish("p1", "orders", 2, saved.content_sha256)
        next_snapshot = drafts.snapshot_published("p1", "orders", 2, saved.content_sha256)
        next_plan = {**plan, "snapshot": next_snapshot.model_dump(mode="json")}
        if case != "allowed_then_revoked":
            membership.replace_execution_approvals(
                "p1",
                (
                    ExecutionApproval(
                        project_id="p1",
                        environment="UAT" if case == "wrong_environment" else "SIT",
                        plan_sha256=checksum(next_plan) if case == "new_version_only" else digest,
                        target_origins=(
                            "https://elsewhere.example"
                            if case == "wrong_origin"
                            else "https://shop.example",
                        ),
                    ),
                ),
            )

    if case == "acknowledged":
        store.ack_runner_command("n", command.command_id, formal=True)
    with psycopg.connect(dsn) as db:
        if case == "expired":
            db.execute("UPDATE resource_leases SET expires_at = clock_timestamp()")
        elif case == "stopping":
            db.execute("UPDATE resource_leases SET stop_requested = true")
        elif case == "superseded":
            db.execute("UPDATE runner_commands SET superseded = true")
        elif case == "snapshot_digest":
            db.execute(
                "UPDATE dataset_execution_plans "
                "SET plan = jsonb_set(plan, '{snapshot,digest}', %s)",
                (Jsonb("0" * 64),),
            )
        elif case == "missing_publication":
            db.execute(
                "UPDATE dataset_execution_plans SET plan = plan #- '{snapshot,payload,publication}'"
            )
        elif case == "audit_error":
            db.execute("ALTER TABLE project_execution_audit ADD CHECK (phase <> 'connection')")

    def catalog():
        if case == "catalog_unavailable":
            raise MemberCatalogUnavailable("synthetic catalog failure")
        if case == "unexpected_error":
            raise RuntimeError("synthetic private error")
        return {"qa": {"p1": "operator"}}

    gateway_store = PostgresLeaseStore(dsn, execution_members=catalog)
    ca, root, pairs = certificates(tmp_path)
    options = {}
    if case != "no_test_nodes":
        options["published_snapshot_test_nodes"] = (
            {"peer"} if case == "other_test_node" else {"n", "peer"}
        )
    server, port = create_server(
        gateway_store,
        "127.0.0.1:0",
        server_key=pairs["server"][0],
        server_chain=pairs["server"][1],
        runner_ca=ca,
        certificate_nodes={
            hashlib.sha256(ssl.PEM_cert_to_DER_cert(pairs[cert][1].decode())).hexdigest(): node
            for cert, node in (("n1", "n"), ("n2", "peer"))
        },
        formal_enabled=case != "disabled",
        **options,
    )
    cert = {"peer": "n2", "unmapped": "unknown"}.get(case, "n1")
    request = wire.AuthorizeConnectionRequest(
        command_id=command.command_id + (case == "wrong_command"),
        fencing_token=lease.fencing_token + (case == "wrong_token"),
        plan_sha256={"wrong_digest": "0" * 64, "bad_digest": "invalid"}.get(case, digest),
    )
    server.start()
    try:
        with grpc.secure_channel(
            f"localhost:{port}", grpc.ssl_channel_credentials(root, *pairs[cert])
        ) as channel:
            authorize = RunnerGatewayStub(channel).AuthorizeConnection
            if case == "allowed_then_revoked":
                assert authorize(request, timeout=3).SerializeToString() == b""
                membership.replace_execution_approvals("p1", ())
            with pytest.raises(grpc.RpcError) as rejected:
                authorize(request, timeout=3)
            assert rejected.value.code() == grpc.StatusCode[status]
            assert rejected.value.details() == details
    finally:
        server.stop(0).wait()

    expected = ["authorized"] if case == "allowed_then_revoked" else []
    if decision:
        expected.append(decision)
    connection = [a for a in membership.execution_audit("p1", 0).items if a.phase == "connection"]
    assert [
        (a.decision, a.actor_member_id, a.plan_sha256, a.fencing_token) for a in connection
    ] == [(item, "qa", digest, lease.fencing_token) for item in expected]
