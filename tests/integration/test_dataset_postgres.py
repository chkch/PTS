"""Control-plane replica contracts backed by real PostgreSQL."""

import asyncio
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pts_platform.control_plane import app_from_environment
from pts_platform.datasets.allocation import plan_unique
from pts_platform.datasets.execution import DatasetExecutionConfig
from pts_platform.datasets.models import ShardDemand
from pts_platform.datasets.parser import DatasetError
from pts_platform.datasets.storage import PostgresDatasetVersionStore
from pts_platform.http_spec.models import HttpConfig, HttpRequestSpec, Layer, checksum
from pts_platform.http_spec.resolver import resolve_http
from pts_platform.leases import (
    AccountDemand,
    LeaseError,
    LeaseKey,
    PostgresLeaseStore,
    Resources,
    RunnerRegistration,
)
from pts_platform.scheduler import RunnerDatasetInput, prepare_dataset_shard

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
