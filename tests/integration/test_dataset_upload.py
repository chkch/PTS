"""Exercise the mounted HTTP route against the persistent version service."""

import json

import httpx
import pytest
from fastapi import FastAPI
from pts_platform.datasets.models import DatasetLimits, DatasetRef
from pts_platform.datasets.parser import DatasetError
from pts_platform.datasets.storage import DatasetVersionStore
from pts_platform.datasets.upload import dataset_upload_router

pytestmark = pytest.mark.anyio

URL = "/projects/p1/datasets/orders/versions/1"
HEADERS = {
    "Content-Type": "text/csv",
    "X-Dataset-Columns": json.dumps([{"name": "quantity", "kind": "integer"}]),
}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def upload(tmp_path):
    path = tmp_path / "datasets.sqlite"
    app = FastAPI()

    def authorize(project_id: str) -> str:
        return {"p1": "p1", "p2": "p1"}.get(project_id)

    app.include_router(
        dataset_upload_router(
            DatasetVersionStore(path), authorize, limits=DatasetLimits(max_bytes=32, max_rows=2)
        )
    )
    return app, DatasetVersionStore(path)


@pytest.mark.parametrize(
    ("media_type", "content"),
    [
        ("text/csv; charset=utf-8", b"quantity\n42\n"),
        ("application/x-ndjson", b'{"quantity":42}\n'),
    ],
)
async def test_upload_publishes_version_and_returns_metadata_for_exact_retry(
    upload, media_type, content
):
    app, store = upload
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        headers = {**HEADERS, "Content-Type": media_type}
        first = await client.put(URL, headers=headers, content=content)
        retry = await client.put(URL, headers=headers, content=content)
        changed = await client.put(URL, headers=headers, content=content.replace(b"42", b"85"))

    assert first.status_code == retry.status_code == 200
    assert first.json() == retry.json() == store.metadata("p1", "orders", 1).model_dump(mode="json")
    assert "rows" not in first.json()
    ref = DatasetRef.model_validate(first.json()["ref"])
    assert store.read("p1", ref).rows == ((42,),)
    assert changed.status_code == 409
    assert changed.json() == {"detail": {"code": "DATASET_VERSION_CONFLICT"}}
    assert store.read("p1", ref).rows == ((42,),)


@pytest.mark.parametrize(
    ("header_changes", "content", "status", "code"),
    [
        ({"Content-Type": "application/json"}, b"", 415, "DATASET_FORMAT_UNSUPPORTED"),
        ({"Content-Encoding": "gzip"}, b"", 415, "DATASET_ENCODING_UNSUPPORTED"),
        ({"X-Dataset-Columns": "{"}, b"", 422, "DATASET_DEFINITION_INVALID"),
        ({"X-Dataset-Columns": " " * 32769}, b"", 422, "DATASET_DEFINITION_INVALID"),
        ({}, b"quantity\nprivate-value\n", 422, "DATASET_TYPE_INVALID"),
        ({}, b"quantity\n1\n2\n3\n", 422, "DATASET_LIMIT_EXCEEDED"),
    ],
)
async def test_invalid_upload_has_no_version_or_raw_values(
    upload, header_changes, content, status, code
):
    app, store = upload
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.put(URL, headers={**HEADERS, **header_changes}, content=content)
    assert response.status_code == status
    assert response.json()["detail"]["code"] == code
    assert "private-value" not in response.text
    with pytest.raises(DatasetError, match="DATASET_VERSION_NOT_FOUND"):
        store.metadata("p1", "orders", 1)


async def test_authorization_and_stream_limit_stop_before_reading_remaining_chunks(upload):
    app, store = upload

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:

        async def denied_body():
            pytest.fail("unauthorized body was read")
            yield b""

        for project_id in ("p2", "p3"):
            denied = await client.put(
                URL.replace("/p1/", f"/{project_id}/"), headers=HEADERS, content=denied_body()
            )
            assert denied.status_code == 403
            assert denied.json() == {"detail": {"code": "PERMISSION_DENIED"}}

        async def oversized_body():
            yield b"quantity\n"
            yield b"0" * 24
            pytest.fail("body was read after exceeding byte limit")

        oversized = await client.put(URL, headers=HEADERS, content=oversized_body())
        assert oversized.status_code == 413
        assert oversized.json() == {"detail": {"code": "DATASET_LIMIT_EXCEEDED"}}

    for project_id in ("p1", "p2", "p3"):
        with pytest.raises(DatasetError, match="DATASET_VERSION_NOT_FOUND"):
            store.metadata(project_id, "orders", 1)


async def test_disconnect_after_valid_partial_file_does_not_publish(upload):
    app, store = upload
    events = iter(
        (
            {"type": "http.request", "body": b"quantity\n42\n", "more_body": True},
            {"type": "http.disconnect"},
        )
    )
    sent = []

    async def receive():
        return next(events)

    async def send(message):
        sent.append(message)

    await app(
        {
            "type": "http",
            "method": "PUT",
            "path": URL,
            "query_string": b"",
            "headers": [(key.lower().encode(), value.encode()) for key, value in HEADERS.items()],
        },
        receive,
        send,
    )
    assert sent[0]["status"] == 400
    assert json.loads(sent[1]["body"]) == {"detail": {"code": "DATASET_UPLOAD_INTERRUPTED"}}
    with pytest.raises(DatasetError, match="DATASET_VERSION_NOT_FOUND"):
        store.metadata("p1", "orders", 1)
