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
