"""The mounted control plane authorizes and prepares pinned dataset execution."""

import hashlib
import json
import sqlite3
from contextlib import closing
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from pts_platform.control_plane import app_from_environment
from pts_platform.datasets.allocation import plan_unique
from pts_platform.datasets.execution import DatasetExecutionConfig
from pts_platform.datasets.models import DatasetRef, ShardDemand
from pts_platform.datasets.parser import DatasetError
from pts_platform.datasets.storage import DatasetVersionStore
from pts_platform.engines.batch import prepare_batch
from pts_platform.http_spec.models import HttpConfig, HttpRequestSpec, Layer
from pts_platform.http_spec.resolver import resolve_http

PROJECT = "/api/v1/projects/p1"
UPLOAD = f"{PROJECT}/datasets/orders/versions/1"
CONFIG = f"{PROJECT}/dataset-execution-config"
TOKEN = "A" * 43
OTHER_TOKEN = "B" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}
CSV = {
    **AUTH,
    "Content-Type": "text/csv",
    "X-Dataset-Columns": json.dumps([{"name": "account"}]),
}
pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def control_plane(tmp_path, monkeypatch):
    path = tmp_path / "datasets.sqlite"
    grants = tmp_path / "writers.json"
    grants.write_text(
        json.dumps(
            [
                {"token_sha256": hashlib.sha256(token.encode()).hexdigest(), "projects": [project]}
                for token, project in ((TOKEN, "p1"), (OTHER_TOKEN, "p2"))
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PTS_PROJECT_WRITERS_FILE", str(grants))
    monkeypatch.delenv("PTS_PROJECT_MEMBERS_FILE", raising=False)
    monkeypatch.setenv("PTS_DATASET_DB", str(path))
    app = app_from_environment()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client, path


@pytest.mark.parametrize("method,url", [("PUT", UPLOAD), ("POST", CONFIG)])
@pytest.mark.parametrize(
    "headers,status",
    [
        ({}, 401),
        ({"Authorization": "Bearer " + "C" * 43, "X-Project-ID": "p1"}, 401),
        (list(AUTH.items()) * 2, 401),
        ({"Authorization": f"Bearer {OTHER_TOKEN}", "X-Project-ID": "p1"}, 403),
    ],
)
async def test_project_permission_precedes_body(control_plane, method, url, headers, status):
    client, _ = control_plane

    async def unread_body():
        pytest.fail("unauthorized body was read")
        yield b""

    response = await client.request(method, url, headers=headers, content=unread_body())
    assert response.status_code == status
    assert response.json()["detail"]["code"] == (
        "AUTHENTICATION_REQUIRED" if status == 401 else "PERMISSION_DENIED"
    )


async def test_uploaded_version_reaches_execution_with_the_pinned_rows(control_plane):
    client, path = control_plane
    first = await client.put(UPLOAD, headers=CSV, content=b"account\nold-one\nold-two\n")
    assert first.status_code == 200
    payload = {
        "dataset_ref": first.json()["ref"],
        "read_policy": {"order": "random", "seed": 1},
    }
    response = await client.post(CONFIG, headers=AUTH, json=payload)
    assert response.status_code == 200
    assert response.json()["dataset_ref"] == payload["dataset_ref"]
    assert "old-one" not in response.text
    current = await client.put(
        UPLOAD.removesuffix("/1") + "/2", headers=CSV, content=b"account\nnew-one\nnew-two\n"
    )
    assert current.status_code == 200

    config = DatasetExecutionConfig.model_validate_json(response.content)
    store = DatasetVersionStore(path)
    demand = (ShardDemand(shard_id="s", row_count=2),)
    allocation = plan_unique(store.metadata("p1", "orders", 1), "p1", "r", demand).allocations[0]
    newer = plan_unique(store.metadata("p1", "orders", 2), "p1", "r", demand).allocations[0]
    with pytest.raises(DatasetError, match="DATASET_ALLOCATION_MISMATCH"):
        config.open_reader(store, "p1", newer)
    with pytest.raises(DatasetError, match="PERMISSION_DENIED"):
        config.open_reader(store, "p2", allocation)
    snapshot = resolve_http(
        HttpRequestSpec(
            project_id="p1",
            request_id="echo",
            path="/v1/echo",
            query=(
                {"name": "namespace", "value": "batch"},
                {"name": "account", "value": "${data.account}"},
            ),
        ),
        (
            Layer(
                scope="environment",
                config=HttpConfig(
                    base_url="http://127.0.0.1:19001",
                    connect_timeout_ms=3000,
                    request_timeout_ms=3000,
                ),
            ),
        ),
    )
    batch = prepare_batch(snapshot, config.open_reader(store, "p1", allocation), 2)
    assert batch.dataset_ref == DatasetRef.model_validate(payload["dataset_ref"])
    assert batch.row_indices == (1, 0)
    assert [
        parse_qs(urlsplit(request["url"]).query)["account"][0] for request in batch.requests
    ] == ["old-two", "old-one"]


@pytest.mark.parametrize(
    "changes,status,code",
    [
        ({"project_id": "p2"}, 403, "PERMISSION_DENIED"),
        ({"version": 2}, 404, "DATASET_VERSION_NOT_FOUND"),
        ({"content_sha256": "1" * 64}, 409, "DATASET_REF_MISMATCH"),
        ({"schema_sha256": "1" * 64}, 409, "DATASET_REF_MISMATCH"),
        ({"schema_sha256": None}, 422, "DATASET_EXECUTION_CONFIG_INVALID"),
    ],
)
async def test_config_requires_the_exact_authorized_reference(control_plane, changes, status, code):
    client, _ = control_plane
    uploaded = await client.put(UPLOAD, headers=CSV, content=b"account\nprivate\n")
    ref = {**uploaded.json()["ref"], **changes}
    response = await client.post(CONFIG, headers=AUTH, json={"dataset_ref": ref})
    assert response.status_code == status
    assert response.json() == {"detail": {"code": code}}


async def test_config_body_is_bounded_and_redacts_invalid_values(control_plane):
    client, _ = control_plane
    oversized = await client.post(
        CONFIG, headers={**AUTH, "Content-Type": "application/json"}, content=b" " * 8193
    )
    assert oversized.status_code == 413
    invalid = await client.post(CONFIG, headers=AUTH, json={"dataset_ref": "private"})
    assert invalid.status_code == 422
    assert "private" not in invalid.text


async def test_config_rejects_corrupted_persisted_content(control_plane):
    client, path = control_plane
    uploaded = await client.put(UPLOAD, headers=CSV, content=b"account\noriginal\n")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE dataset_versions SET content = ?", (b"account\nchanged\n",))
    response = await client.post(CONFIG, headers=AUTH, json={"dataset_ref": uploaded.json()["ref"]})
    assert response.status_code == 500
    assert response.json() == {"detail": {"code": "DATASET_VERSION_CORRUPT"}}


async def test_project_roles_gate_upload_and_execution_config(tmp_path, monkeypatch):
    editor = TOKEN
    operator = OTHER_TOKEN
    members = tmp_path / "members.json"
    members.write_text(
        json.dumps(
            [
                {
                    "member_id": "editor",
                    "token_sha256": hashlib.sha256(editor.encode()).hexdigest(),
                    "project_roles": {"p1": "editor", "p2": "viewer"},
                },
                {
                    "member_id": "operator",
                    "token_sha256": hashlib.sha256(operator.encode()).hexdigest(),
                    "project_roles": {"p1": "operator"},
                },
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.delenv("PTS_PROJECT_WRITERS_FILE", raising=False)
    monkeypatch.setenv("PTS_PROJECT_MEMBERS_FILE", str(members))
    monkeypatch.setenv("PTS_DATASET_DB", str(tmp_path / "datasets.sqlite"))
    app = app_from_environment()
    operator_auth = {"Authorization": f"Bearer {operator}"}

    async def unread_body():
        pytest.fail("unauthorized body was read")
        yield b""

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        uploaded = await client.put(UPLOAD, headers=CSV, content=b"account\nprivate\n")
        assert uploaded.status_code == 200
        ref = uploaded.json()["ref"]
        result = await client.post(CONFIG, headers=operator_auth, json={"dataset_ref": ref})
        assert result.status_code == 200
        assert result.json()["dataset_ref"] == ref
        assert "private" not in result.text

        for method, url, headers in (
            ("PUT", UPLOAD, operator_auth),
            ("PUT", UPLOAD.replace("/p1/", "/p2/"), AUTH),
            ("POST", CONFIG.replace("/p1/", "/p2/"), AUTH),
            ("POST", CONFIG.replace("/p1/", "/p2/"), operator_auth),
        ):
            denied = await client.request(method, url, headers=headers, content=unread_body())
            assert denied.status_code == 403
            assert denied.json() == {"detail": {"code": "PERMISSION_DENIED"}}

        denied = await client.post(
            CONFIG, headers=operator_auth, json={"dataset_ref": {**ref, "project_id": "p2"}}
        )
        assert denied.status_code == 403


@pytest.mark.parametrize("invalid", ["role", "duplicate_key", "credential", "member_id"])
async def test_invalid_membership_configuration_prevents_startup(tmp_path, monkeypatch, invalid):
    digest = hashlib.sha256(TOKEN.encode()).hexdigest()
    entry = {"member_id": "qa", "token_sha256": digest, "project_roles": {"p1": "editor"}}
    members = tmp_path / "members.json"
    text = json.dumps([entry])
    monkeypatch.delenv("PTS_PROJECT_WRITERS_FILE", raising=False)
    if invalid == "role":
        text = text.replace("editor", "unknown")
    elif invalid == "duplicate_key":
        text = text.replace('"p1": "editor"', '"p1": "viewer", "p1": "editor"')
    elif invalid == "member_id":
        text = json.dumps([entry, {**entry, "token_sha256": "b" * 64}])
    else:
        writers = tmp_path / "writers.json"
        writers.write_text(json.dumps([{"token_sha256": digest, "projects": ["p2"]}]))
        monkeypatch.setenv("PTS_PROJECT_WRITERS_FILE", str(writers))
    members.write_text(text, encoding="utf-8")
    monkeypatch.setenv("PTS_PROJECT_MEMBERS_FILE", str(members))
    monkeypatch.setenv("PTS_DATASET_DB", str(tmp_path / "datasets.sqlite"))
    with pytest.raises(ValueError):
        app_from_environment()
