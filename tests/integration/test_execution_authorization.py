"""Authorization checks use project roles and exact, operator-owned approvals."""

import hashlib
import json

import httpx
import pytest
from pts_platform.control_plane import app_from_environment

TOKEN = "A" * 43
PATH = "/api/v1/projects/p1/execution-authorization"
REQUEST = {
    "environment": "SIT",
    "plan_sha256": "a" * 64,
    "target_origins": ["https://api.example.test", "http://worker.example.test:8080"],
}


@pytest.fixture
def configure(tmp_path, monkeypatch):
    def setup(role="operator", approvals=({"project_id": "p1", **REQUEST},)):
        digest = hashlib.sha256(TOKEN.encode()).hexdigest()
        principals = tmp_path / "principals.json"
        monkeypatch.delenv("PTS_PROJECT_MEMBERS_FILE", raising=False)
        monkeypatch.delenv("PTS_PROJECT_WRITERS_FILE", raising=False)
        monkeypatch.delenv("PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN", raising=False)
        monkeypatch.delenv("PTS_DATASET_POSTGRES_DSN", raising=False)
        if role == "writer":
            principals.write_text(json.dumps([{"token_sha256": digest, "projects": ["p1"]}]))
            monkeypatch.setenv("PTS_PROJECT_WRITERS_FILE", str(principals))
        else:
            principals.write_text(
                json.dumps(
                    [{"member_id": "member", "token_sha256": digest, "project_roles": {"p1": role}}]
                )
            )
            monkeypatch.setenv("PTS_PROJECT_MEMBERS_FILE", str(principals))
        monkeypatch.setenv("PTS_DATASET_DB", str(tmp_path / "data.sqlite"))
        monkeypatch.delenv("PTS_EXECUTION_APPROVALS_FILE", raising=False)
        if approvals is not None:
            path = tmp_path / "approvals.json"
            path.write_text(json.dumps(approvals))
            monkeypatch.setenv("PTS_EXECUTION_APPROVALS_FILE", str(path))
        return app_from_environment()

    return setup


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("role", "project", "authenticated", "status"),
    [
        ("operator", "p1", True, 204),
        ("operator", "p2", True, 403),
        ("editor", "p1", True, 403),
        ("viewer", "p1", True, 403),
        ("writer", "p1", True, 403),
        ("operator", "p1", False, 401),
    ],
)
async def test_execution_role_precedes_body(configure, role, project, authenticated, status):
    async def unread():
        pytest.fail("unauthorized request body was read")
        yield b""

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=configure(role)), base_url="http://test"
    ) as client:
        response = await client.post(
            PATH.replace("/p1/", f"/{project}/"),
            headers={"Authorization": f"Bearer {TOKEN}"} if authenticated else {},
            **({"json": REQUEST} if status == 204 else {"content": unread()}),
        )
    assert response.status_code == status
    if status == 204:
        assert response.content == b""


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("changes", "approvals_enabled", "status"),
    [
        ({"target_origins": REQUEST["target_origins"][::-1]}, True, 204),
        ({"environment": "PRE"}, True, 403),
        ({"environment": "PRO"}, True, 422),
        ({"plan_sha256": "b" * 64}, True, 403),
        ({"target_origins": REQUEST["target_origins"][:1]}, True, 403),
        ({"target_origins": ["https://other.example.test"]}, True, 403),
        ({"target_origins": ["https://api.example.test/path"]}, True, 422),
        ({"target_origins": ["https://api.example.test:443"]}, True, 422),
        ({"target_origins": ["https://user@api.example.test"]}, True, 422),
        ({"target_origins": ["https://169.254.169.254"]}, True, 422),
        ({"target_origins": ["https://api.example.test"] * 2}, True, 422),
        ({}, False, 403),
    ],
)
async def test_execution_requires_exact_approved_plan(
    configure, changes, approvals_enabled, status
):
    app = configure() if approvals_enabled else configure(approvals=None)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            PATH, headers={"Authorization": f"Bearer {TOKEN}"}, json=REQUEST | changes
        )
    assert response.status_code == status
    assert "example.test" not in response.text


def test_duplicate_approval_prevents_startup(configure):
    with pytest.raises(ValueError, match="duplicate execution approval"):
        configure(approvals=[{"project_id": "p1", **REQUEST}] * 2)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("content", "extra_headers", "status"),
    [
        (b"{}", {"content-type": "text/plain"}, 415),
        (b"{}", {"content-encoding": "gzip"}, 415),
        (b"x" * (12 * 1024 + 1), {}, 413),
        (b'{"environment":"SIT","environment":"PRE"}', {}, 422),
    ],
)
async def test_execution_body_is_bounded_and_strict(configure, content, extra_headers, status):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=configure()), base_url="http://test"
    ) as client:
        response = await client.post(
            PATH,
            headers={
                "Authorization": f"Bearer {TOKEN}",
                "content-type": "application/json",
                **extra_headers,
            },
            content=content,
        )
    assert response.status_code == status
