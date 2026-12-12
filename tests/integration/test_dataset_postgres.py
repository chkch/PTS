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
    from pts_platform.datasets.storage import PostgresDatasetVersionStore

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
