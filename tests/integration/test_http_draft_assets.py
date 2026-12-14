"""Exercise saved HTTP drafts against both control-plane storage backends."""

import asyncio
import hashlib
import json
import os
import socket
import sqlite3
from dataclasses import replace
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
from pts_platform.execution_authorization import ExecutionApproval
from pts_platform.http_spec import scenarios
from pts_platform.http_spec.assets import PublishedSnapshot
from pts_platform.http_spec.models import Snapshot, checksum
from pts_platform.http_spec.runtime import PreparationError, prepare_request
from pts_platform.http_spec.scenarios import (
    SerialHttpScenarioSnapshot,
    SerialHttpStepResponse,
    prepare_next_serial_step,
)
from pts_platform.project_membership import PostgresProjectMembership
from pts_platform.version_storage import PostgresVersionRows, SQLiteVersionRows, VersionTable

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "/api/v1/projects/p1"
ASSET = f"{PROJECT}/apis/status/versions"
TOKEN = "C" * 43
VIEWER = "D" * 43
OTHER = "E" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}
OTHER_AUTH = {"Authorization": f"Bearer {OTHER}"}
DRAFT = {
    "spec": {"project_id": "p1", "request_id": "status", "path": "/status"},
    "config": {
        "base_url": "http://127.0.0.1:3999",
        "headers": [
            {"name": "Authorization", "value": {"secret_id": "qa-token", "version": 2}},
            {"name": "X-Stage", "value": "smoke"},
        ],
    },
}
pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(params=["sqlite", "postgres"])
def storage(request, monkeypatch, tmp_path):
    members = tmp_path / "members.json"
    roles = [
        ("editor", TOKEN, {"p1": "editor"}),
        ("viewer", VIEWER, {"p1": "viewer"}),
        ("other", OTHER, {"p2": "editor"}),
    ]
    members.write_text(
        json.dumps(
            [
                {
                    "member_id": member,
                    "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
                    "project_roles": projects,
                }
                for member, token, projects in roles
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PTS_PROJECT_MEMBERS_FILE", str(members))
    for key in (
        "PTS_PROJECT_WRITERS_FILE",
        "PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN",
        "PTS_DATASET_POSTGRES_DSN",
        "PTS_DATASET_DB",
        "PTS_EXECUTION_APPROVALS_FILE",
        "PTS_HTTP_DEBUG_FIXTURES_FILE",
    ):
        monkeypatch.delenv(key, raising=False)

    if request.param == "sqlite":
        path = tmp_path / "data.sqlite"
        monkeypatch.setenv("PTS_DATASET_DB", str(path))
        yield path
        return

    base = os.getenv("PTS_TEST_POSTGRES_DSN")
    if not base:
        pytest.skip("PTS_TEST_POSTGRES_DSN is required for real PostgreSQL integration")
    schema_name = f"draft_assets_{uuid4().hex}"
    schema = sql.Identifier(schema_name)
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        try:
            dsn = make_conninfo(base, options=f"-c search_path={schema_name}")
            monkeypatch.setenv("PTS_POSTGRES_DSN", dsn)
            command.upgrade(Config(ROOT / "alembic.ini"), "head")
            monkeypatch.setenv("PTS_DATASET_POSTGRES_DSN", dsn)
            yield dsn
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


def client():
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_from_environment()),
        base_url="http://127.0.0.1",
    )


async def test_round_trip_through_import_edit_and_new_instance(storage):
    version = 10**30
    url = f"{ASSET}/{version}"
    async with client() as first:
        imported = await first.post(
            f"{PROJECT}/http-request-drafts",
            headers=AUTH,
            json={"request_id": "status", "source": "http://127.0.0.1:3999/status"},
        )
        assert imported.status_code == 200
        draft = imported.json()
        draft["config"]["headers"] = DRAFT["config"]["headers"]
        edited = await first.post(f"{PROJECT}/http-request-drafts/edit", headers=AUTH, json=draft)
        assert edited.status_code == 200
        written = await first.put(url, headers=AUTH, json=draft)
        assert written.status_code == 200
        assert written.headers["cache-control"] == "no-store"

    payload = written.json()
    assert payload["version"] == version
    assert payload["status"] == "draft"
    assert payload["draft"] == edited.json()
    canonical = json.dumps(
        edited.json(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()
    assert payload["content_sha256"] == hashlib.sha256(canonical).hexdigest()
    assert payload["draft"]["config"]["headers"][0] == {
        "name": "authorization",
        "value": {"secret_id": "qa-token", "version": 2},
        "sensitive": False,
    }
    # Reconstructing the control plane must load the committed version.
    async with client() as second:
        loaded = await second.get(url, headers=AUTH)
        assert loaded.status_code == 200
        assert loaded.headers["cache-control"] == "no-store"
        assert loaded.json() == payload
        exact_retry = await second.put(url, headers=AUTH, json=edited.json())
        assert exact_retry.status_code == 200
        assert exact_retry.json() == payload
        missing = await second.get(f"{ASSET}/{version + 1}", headers=AUTH)
        assert missing.status_code == 404


async def test_project_and_role_isolation(storage):
    async def unread_body():
        pytest.fail("unauthorized PUT read the request body")
        yield b"{}"

    url = f"{ASSET}/1"
    other_url = url.replace("/p1/", "/p2/")
    async with client() as api:
        assert (await api.put(url, headers=AUTH, json=DRAFT)).status_code == 200
        for headers, status in (
            ({}, 401),
            ({"Authorization": f"Bearer {VIEWER}"}, 403),
            (OTHER_AUTH, 403),
        ):
            assert (await api.get(url, headers=headers)).status_code == status
            response = await api.put(
                url, headers={**headers, "Content-Type": "application/json"}, content=unread_body()
            )
            assert response.status_code == status
        assert (await api.get(other_url, headers=OTHER_AUTH)).status_code == 404
        assert (await api.put(other_url, headers=OTHER_AUTH, json=DRAFT)).status_code == 422
        other_draft = {**DRAFT, "spec": {**DRAFT["spec"], "project_id": "p2", "path": "/other"}}
        assert (await api.put(other_url, headers=OTHER_AUTH, json=other_draft)).status_code == 200
        assert (await api.get(other_url, headers=AUTH)).status_code == 403
        assert (await api.get(other_url, headers=OTHER_AUTH)).json()["draft"]["spec"]["path"] == (
            "/other"
        )
        assert (await api.get(url, headers=AUTH)).json()["draft"]["spec"]["path"] == "/status"


async def test_invalid_submissions_are_redacted_and_never_saved(storage):
    marker = "synthetic-private-marker"
    url = f"{ASSET}/1"
    candidates = [
        ({**DRAFT, "spec": {**DRAFT["spec"], "request_id": marker}}, url),
        (DRAFT, f"{ASSET}/{marker}"),
        (DRAFT, f"{ASSET}/0"),
        (DRAFT, f"{ASSET}/01"),
        (DRAFT, url.replace("/status/", "/%00/")),
        (
            {**DRAFT, "config": {**DRAFT["config"], "base_url": f"http://{marker}@localhost"}},
            url,
        ),
    ]
    for name, value, sensitive in [
        ("AUTHORIZATION", marker, False),
        ("X-Private", marker, True),
        ("Cookie", {"secret_id": marker, "version": 0}, False),
        ("X-Api-Key", {"secret_id": "qa-token", "version": 1, "plaintext": marker}, False),
    ]:
        config = {
            **DRAFT["config"],
            "headers": [{"name": name, "value": value, "sensitive": sensitive}],
        }
        candidates.append(({**DRAFT, "config": config}, url))

    async with client() as api:
        for draft, path in candidates:
            result = await api.put(path, headers=AUTH, json=draft)
            assert result.status_code == 422
            assert result.json() == {"detail": {"code": "HTTP_REQUEST_DRAFT_INVALID"}}
        for content, status in [
            (b'{"spec":{},"spec":{}}', 422),
            (b" " * (64 * 1024 + 1), 413),
        ]:
            result = await api.put(
                url, headers={**AUTH, "Content-Type": "application/json"}, content=content
            )
            assert result.status_code == status
        assert (await api.put(url, headers=AUTH, content=b"{}")).status_code == 415
        assert (await api.get(f"{ASSET}/{marker}", headers=AUTH)).json() == {
            "detail": {"code": "HTTP_REQUEST_DRAFT_INVALID"}
        }
        assert (await api.get(url, headers=AUTH)).status_code == 404


async def test_concurrent_saves_preserve_the_winner_and_older_version(storage):
    async with client() as first, client() as second:
        old = await first.put(f"{ASSET}/1", headers=AUTH, json=DRAFT)
        assert old.status_code == 200
        changed = {**DRAFT, "spec": {**DRAFT["spec"], "path": "/candidate"}}
        url = f"{ASSET}/2"
        writes = await asyncio.gather(
            first.put(url, headers=AUTH, json=DRAFT),
            second.put(url, headers=AUTH, json=changed),
        )
        assert sorted(reply.status_code for reply in writes) == [200, 409]
        winner = next(reply.json() for reply in writes if reply.status_code == 200)
        loser = next(reply.json() for reply in writes if reply.status_code == 409)
        assert loser == {"detail": {"code": "HTTP_REQUEST_DRAFT_VERSION_CONFLICT"}}
        assert (await second.get(url, headers=AUTH)).json() == winner
        assert (await second.get(f"{ASSET}/1", headers=AUTH)).json() == old.json()


async def test_corrupted_draft_returns_fixed_error(storage):
    url = f"{ASSET}/1"
    async with client() as api:
        written = await api.put(url, headers=AUTH, json=DRAFT)
        assert written.status_code == 200
        unsafe = dict(written.json()["draft"])
        unsafe["config"]["headers"][0]["value"] = "synthetic-private-marker"
        content = json.dumps(
            unsafe, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        checksum = hashlib.sha256(content).hexdigest()
        if isinstance(storage, Path):
            with sqlite3.connect(storage) as db:
                db.execute(
                    "UPDATE http_draft_versions SET content = ?, content_sha256 = ?",
                    (content, checksum),
                )
        else:
            with psycopg.connect(storage) as db:
                db.execute(
                    "UPDATE http_draft_versions SET content = %s, content_sha256 = %s",
                    (content, checksum),
                )
        loaded = await api.get(url, headers=AUTH)
        assert loaded.status_code == 500
        assert loaded.json() == {"detail": {"code": "HTTP_REQUEST_DRAFT_VERSION_CORRUPT"}}
        publication = await api.put(
            f"{url}/publication", headers=AUTH, json={"content_sha256": checksum}
        )
        assert publication.status_code == 500
        assert publication.json() == loaded.json()


async def test_publish_fixed_version_and_retry_across_instances(storage, monkeypatch):
    def unexpected_connection(*args, **kwargs):
        pytest.fail("publication attempted a target connection")

    monkeypatch.setattr(socket, "getaddrinfo", unexpected_connection)
    monkeypatch.setattr(socket.socket, "connect", unexpected_connection)
    version = 10**30
    url = f"{ASSET}/{version}"
    publication = f"{url}/publication"
    async with client() as first, client() as second:
        saved = await first.put(url, headers=AUTH, json=DRAFT)
        assert saved.status_code == 200
        submission = {"content_sha256": saved.json()["content_sha256"]}
        expected = {
            **submission,
            "project_id": "p1",
            "request_id": "status",
            "version": version,
            "status": "published",
        }
        replies = await asyncio.gather(
            first.put(publication, headers=AUTH, json=submission),
            second.put(publication, headers=AUTH, json=submission),
            second.put(publication, headers=AUTH, json={"content_sha256": "0" * 64}),
        )
        for reply in replies[:2]:
            assert reply.status_code == 200
            assert reply.headers["cache-control"] == "no-store"
            assert reply.json() == expected
        assert replies[2].status_code == 409
        assert replies[2].json() == {"detail": {"code": "HTTP_REQUEST_DRAFT_REF_MISMATCH"}}
        changed = {**DRAFT, "spec": {**DRAFT["spec"], "path": "/new"}}
        assert (await second.put(f"{ASSET}/{version + 1}", headers=AUTH, json=changed)).is_success

    async with client() as restarted:
        retry = await restarted.put(publication, headers=AUTH, json=submission)
        assert retry.status_code == 200
        assert retry.json() == expected
        assert (await restarted.get(url, headers=AUTH)).json() == saved.json()
    connect = sqlite3.connect if isinstance(storage, Path) else psycopg.connect
    with connect(storage) as db:
        assert db.execute(
            "SELECT project_id, request_id, version, content_sha256, content "
            "FROM http_api_publications"
        ).fetchall() == [("p1", "status", str(version), submission["content_sha256"], b"")]


async def test_publish_rejects_missing_invalid_and_unauthorized_versions(storage):
    url = f"{ASSET}/1"
    publication = f"{url}/publication"

    async def unread_body():
        pytest.fail("unauthorized publication read the request body")
        yield b"{}"

    async with client() as api:
        saved = await api.put(url, headers=AUTH, json=DRAFT)
        assert saved.status_code == 200
        submission = {"content_sha256": saved.json()["content_sha256"]}
        for headers, status in (
            ({}, 401),
            ({"Authorization": f"Bearer {VIEWER}"}, 403),
            (OTHER_AUTH, 403),
        ):
            reply = await api.put(
                publication,
                headers={**headers, "Content-Type": "application/json"},
                content=unread_body(),
            )
            assert reply.status_code == status

        for path, headers in (
            (f"{ASSET}/2/publication", AUTH),
            (publication.replace("/status/", "/missing/"), AUTH),
            (publication.replace("/p1/", "/p2/"), OTHER_AUTH),
        ):
            reply = await api.put(path, headers=headers, json=submission)
            assert reply.status_code == 404
            assert reply.json() == {"detail": {"code": "HTTP_REQUEST_DRAFT_VERSION_NOT_FOUND"}}

        for invalid in ({}, {"content_sha256": "private-marker"}, {**submission, "draft": DRAFT}):
            reply = await api.put(publication, headers=AUTH, json=invalid)
            assert reply.status_code == 422
            assert reply.json() == {"detail": {"code": "HTTP_REQUEST_DRAFT_PUBLICATION_INVALID"}}
        denied = await api.put(publication, headers=AUTH, json={"content_sha256": "0" * 64})
        assert denied.status_code == 409
        connect = sqlite3.connect if isinstance(storage, Path) else psycopg.connect
        with connect(storage) as db:
            assert db.execute("SELECT COUNT(*) FROM http_api_publications").fetchone() == (0,)
        assert (await api.put(publication, headers=AUTH, json=submission)).status_code == 200


async def test_resolve_published_version_across_instances(storage, monkeypatch):
    def unexpected_connection(*args, **kwargs):
        pytest.fail("resolution attempted a target connection")

    monkeypatch.setattr(socket, "getaddrinfo", unexpected_connection)
    monkeypatch.setattr(socket.socket, "connect", unexpected_connection)
    version = 10**30
    url = f"{ASSET}/{version}"
    publication = f"{url}/publication"
    changed = {**DRAFT, "spec": {**DRAFT["spec"], "path": "/new"}}
    async with client() as first:
        saved = await first.put(url, headers=AUTH, json=DRAFT)
        assert saved.is_success
        digest = {"content_sha256": saved.json()["content_sha256"]}
        published = await first.put(publication, headers=AUTH, json=digest)
        assert published.is_success
        newer = await first.put(f"{ASSET}/{version + 1}", headers=AUTH, json=changed)
        assert newer.is_success
        assert newer.json()["content_sha256"] != digest["content_sha256"]

    async with client() as restarted:
        result = await restarted.get(publication, headers=AUTH, params=digest)
        assert result.status_code == 200
        assert result.headers["cache-control"] == "no-store"
        assert result.json() == published.json()
        assert (await restarted.get(url, headers=AUTH)).json() == saved.json()

        wrong = await restarted.get(
            publication, headers=AUTH, params={"content_sha256": newer.json()["content_sha256"]}
        )
        assert wrong.status_code == 409
        assert wrong.json() == {"detail": {"code": "HTTP_REQUEST_DRAFT_REF_MISMATCH"}}


async def test_snapshot_binds_the_published_draft_across_instances(storage, monkeypatch):
    def unexpected_connection(*args, **kwargs):
        pytest.fail("snapshot generation attempted a target connection")

    monkeypatch.setattr(socket, "getaddrinfo", unexpected_connection)
    monkeypatch.setattr(socket.socket, "connect", unexpected_connection)
    version = 10**30
    publication = f"{ASSET}/{version}/publication"
    snapshot_url = f"{publication}/snapshot"
    changed = {**DRAFT, "spec": {**DRAFT["spec"], "path": "/new"}}
    async with client() as first:
        saved = await first.put(f"{ASSET}/{version}", headers=AUTH, json=DRAFT)
        assert saved.is_success
        digest = {"content_sha256": saved.json()["content_sha256"]}
        published = await first.put(publication, headers=AUTH, json=digest)
        assert published.is_success
        result = await first.get(snapshot_url, headers=AUTH, params=digest)
        assert result.status_code == 200
        assert result.headers["cache-control"] == "no-store"
        payload = result.json()["payload"]
        assert payload["publication"] == published.json()
        snapshot = PublishedSnapshot.model_validate_json(result.content)
        with pytest.raises(ValueError, match="Extra inputs are not permitted"):
            Snapshot.model_validate_json(result.content)
        assert snapshot.payload.spec.path == "/status"
        assert snapshot.payload.config.connect_timeout_ms == 5000
        assert snapshot.payload.config.headers[0].model_dump() == {
            "name": "authorization",
            "value": {"secret_id": "qa-token", "version": 2},
            "sensitive": False,
        }

        newer = await first.put(f"{ASSET}/{version + 1}", headers=AUTH, json=changed)
        assert newer.is_success
        newer_digest = {"content_sha256": newer.json()["content_sha256"]}
        assert newer_digest != digest

    async with client() as restarted:
        old = await restarted.get(snapshot_url, headers=AUTH, params=digest)
        assert old.status_code == 200
        assert old.content == result.content

        wrong = await restarted.get(snapshot_url, headers=AUTH, params=newer_digest)
        assert wrong.status_code == 409
        assert wrong.json() == {"detail": {"code": "HTTP_REQUEST_DRAFT_REF_MISMATCH"}}

    tampered = result.json()
    tampered["payload"]["publication"]["version"] = version + 1
    with pytest.raises(ValueError, match="snapshot digest mismatch"):
        PublishedSnapshot.model_validate(tampered)


@pytest.mark.parametrize("suffix", ["", "/snapshot"], ids=["reference", "snapshot"])
async def test_resolve_requires_project_permission_valid_digest_and_publication(storage, suffix):
    url = f"{ASSET}/1"
    publication = f"{url}/publication"
    other_url = url.replace("/p1/", "/p2/")
    async with client() as api:
        saved = await api.put(url, headers=AUTH, json=DRAFT)
        assert saved.is_success
        digest = {"content_sha256": saved.json()["content_sha256"]}
        missing = await api.get(f"{publication}{suffix}", headers=AUTH, params=digest)
        assert missing.status_code == 404
        assert missing.json() == {"detail": {"code": "HTTP_REQUEST_DRAFT_PUBLICATION_NOT_FOUND"}}
        connect = sqlite3.connect if isinstance(storage, Path) else psycopg.connect
        with connect(storage) as db:
            assert db.execute("SELECT COUNT(*) FROM http_api_publications").fetchone() == (0,)
        assert (await api.put(publication, headers=AUTH, json=digest)).is_success

        for headers, status in (
            ({}, 401),
            ({"Authorization": f"Bearer {VIEWER}"}, 403),
            (OTHER_AUTH, 403),
        ):
            response = await api.get(f"{publication}{suffix}", headers=headers)
            assert response.status_code == status

        other_draft = {**DRAFT, "spec": {**DRAFT["spec"], "project_id": "p2"}}
        other = await api.put(other_url, headers=OTHER_AUTH, json=other_draft)
        assert other.is_success
        response = await api.get(
            f"{other_url}/publication{suffix}", headers=OTHER_AUTH, params=digest
        )
        assert response.status_code == 404
        assert response.json() == missing.json()

        for params in ({}, {"content_sha256": "private-marker"}, list(digest.items()) * 2):
            response = await api.get(f"{publication}{suffix}", headers=AUTH, params=params)
            assert response.status_code == 422
            assert response.json() == {"detail": {"code": "HTTP_REQUEST_DRAFT_PUBLICATION_INVALID"}}

        invalid_version = await api.get(
            f"{ASSET}/01/publication{suffix}", headers=AUTH, params=digest
        )
        assert invalid_version.status_code == 422
        assert invalid_version.json() == {"detail": {"code": "HTTP_REQUEST_DRAFT_INVALID"}}


@pytest.mark.parametrize(
    "corruption",
    [
        "UPDATE http_api_publications SET content = 'synthetic-private-marker'",
        f"UPDATE http_api_publications SET content_sha256 = '{'0' * 64}'",
        "UPDATE http_draft_versions SET content = 'synthetic-private-marker'",
        "DELETE FROM http_draft_versions",
    ],
    ids=["marker-content", "marker-digest", "draft-content", "missing-draft"],
)
@pytest.mark.parametrize("suffix", ["", "/snapshot"], ids=["reference", "snapshot"])
async def test_resolve_rejects_corrupt_published_versions(storage, corruption, suffix):
    if corruption == "DELETE FROM http_draft_versions" and not isinstance(storage, Path):
        pytest.skip("PostgreSQL prevents orphan publications with a foreign key")
    url = f"{ASSET}/1"
    publication = f"{url}/publication"
    async with client() as api:
        saved = await api.put(url, headers=AUTH, json=DRAFT)
        assert saved.is_success
        digest = {"content_sha256": saved.json()["content_sha256"]}
        assert (await api.put(publication, headers=AUTH, json=digest)).is_success
        connect = sqlite3.connect if isinstance(storage, Path) else psycopg.connect
        with connect(storage) as db:
            db.execute(corruption)
        result = await api.get(f"{publication}{suffix}", headers=AUTH, params=digest)
        assert result.status_code == 500
        assert result.json() == {"detail": {"code": "HTTP_REQUEST_DRAFT_VERSION_CORRUPT"}}


SCENARIO_VALIDATION = f"{PROJECT}/http-scenario-drafts/validate"


async def _scenario_asset(
    api,
    request_id,
    version,
    *,
    project="p1",
    publish=True,
    query=(),
    method="GET",
    path=None,
    body_json=None,
    config=None,
):
    url = f"/api/v1/projects/{project}/apis/{request_id}/versions/{version}"
    draft = {
        "spec": {
            "project_id": project,
            "request_id": request_id,
            "method": method,
            "path": path if path is not None else f"/v{version}",
            "query": [{"name": name, "value": value} for name, value in query],
            "body_json": body_json,
        },
        "config": {"base_url": "https://example.invalid", **(config or {})},
    }
    headers = AUTH if project == "p1" else OTHER_AUTH
    saved = await api.put(url, headers=headers, json=draft)
    assert saved.status_code == 200
    digest = {"content_sha256": saved.json()["content_sha256"]}
    reference = {
        "project_id": project,
        "request_id": request_id,
        "version": version,
        "status": "published",
        **digest,
    }
    if publish:
        response = await api.put(f"{url}/publication", headers=headers, json=digest)
        assert response.status_code == 200
        assert response.json() == reference
    return reference


@pytest.fixture
def forbid_target_connections(monkeypatch):
    def unexpected_connection(*args, **kwargs):
        pytest.fail("offline scenario operation attempted a target connection")

    monkeypatch.setattr(socket, "getaddrinfo", unexpected_connection)
    monkeypatch.setattr(socket.socket, "connect", unexpected_connection)


async def test_serial_scenario_preserves_order_and_pinned_versions(
    storage, forbid_target_connections
):
    async with client() as api:
        first = await _scenario_asset(api, "create", 1)
        second = await _scenario_asset(api, "query", 1)
        newer = await _scenario_asset(api, "create", 2)
        assert first["content_sha256"] != newer["content_sha256"]

    async with client() as restarted:
        for steps in ([second, first, second, newer], [newer, second, first]):
            draft = {"mode": "serial", "steps": steps}
            result = await restarted.post(SCENARIO_VALIDATION, headers=AUTH, json=draft)
            assert result.status_code == 200
            assert result.json() == {
                "mode": "serial",
                "steps": [{**step, "on_failure": "stop_transaction"} for step in steps],
            }
            assert result.headers["cache-control"] == "no-store"

    connect = sqlite3.connect if isinstance(storage, Path) else psycopg.connect
    with connect(storage) as db:
        assert db.execute("SELECT COUNT(*) FROM http_draft_versions").fetchone() == (3,)
        assert db.execute("SELECT COUNT(*) FROM http_api_publications").fetchone() == (3,)


async def test_serial_scenario_checks_authorization_before_body(storage, forbid_target_connections):
    async def unread_body():
        pytest.fail("unauthorized scenario read the request body")
        yield b"{}"

    async with client() as api:
        for headers, status in (
            ({}, 401),
            ({"Authorization": f"Bearer {VIEWER}"}, 403),
            (OTHER_AUTH, 403),
        ):
            reply = await api.post(
                SCENARIO_VALIDATION,
                headers={**headers, "Content-Type": "application/json"},
                content=unread_body(),
            )
            assert reply.status_code == status


async def test_serial_scenario_rejects_unpublished_digest_mismatch_and_cross_project(
    storage, forbid_target_connections
):
    async with client() as api:
        valid = await _scenario_asset(api, "create", 1)
        unpublished = await _scenario_asset(api, "create", 2, publish=False)
        foreign = await _scenario_asset(api, "create", 1, project="p2")
        mismatch = {**valid, "content_sha256": unpublished["content_sha256"]}
        for steps, status, error in (
            ([valid, unpublished], 404, "HTTP_REQUEST_DRAFT_PUBLICATION_NOT_FOUND"),
            ([valid, mismatch], 409, "HTTP_REQUEST_DRAFT_REF_MISMATCH"),
            ([valid, foreign], 422, "HTTP_SCENARIO_DRAFT_INVALID"),
            ([unpublished, foreign], 422, "HTTP_SCENARIO_DRAFT_INVALID"),
            ([mismatch, unpublished], 409, "HTTP_REQUEST_DRAFT_REF_MISMATCH"),
        ):
            reply = await api.post(
                SCENARIO_VALIDATION, headers=AUTH, json={"mode": "serial", "steps": steps}
            )
            assert reply.status_code == status
            assert reply.json() == {"detail": {"code": error}}

    connect = sqlite3.connect if isinstance(storage, Path) else psycopg.connect
    with connect(storage) as db:
        assert db.execute("SELECT COUNT(*) FROM http_draft_versions").fetchone() == (3,)
        assert db.execute("SELECT COUNT(*) FROM http_api_publications").fetchone() == (2,)


async def test_serial_scenario_rejects_invalid_shape(storage, forbid_target_connections):
    async with client() as api:
        ref = await _scenario_asset(api, "create", 1)
        drafts = [
            {"steps": [ref]},
            {"mode": "parallel", "steps": [ref]},
            {"mode": "serial", "steps": []},
            {"mode": "serial", "steps": [ref] * 101},
            {"mode": "serial", "steps": [ref], "weight": 1},
        ]
        for changes in (
            {"version": "latest"},
            {"version": "1"},
            {"version": True},
            {"version": 0},
            {"version": 10**128},
            {"request_id": "create\x00"},
            {"status": "draft"},
            {"content_sha256": "synthetic-private-marker"},
            {"body": "synthetic-private-marker"},
        ):
            drafts.append({"mode": "serial", "steps": [{**ref, **changes}]})
        drafts.append(
            {
                "mode": "serial",
                "steps": [{key: value for key, value in ref.items() if key != "content_sha256"}],
            }
        )
        for draft in drafts:
            reply = await api.post(SCENARIO_VALIDATION, headers=AUTH, json=draft)
            assert reply.status_code == 422
            assert reply.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_INVALID"}}

        oversized = await api.post(
            SCENARIO_VALIDATION,
            headers={**AUTH, "Content-Type": "application/json"},
            content=b" " * (64 * 1024) + b"{}",
        )
        assert oversized.status_code == 413
        assert oversized.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_LIMIT_EXCEEDED"}}


SCENARIO_VERSION = f"{PROJECT}/http-scenario-drafts/checkout/versions"


async def test_serial_scenario_rejects_unsupported_failure_policy(
    storage, forbid_target_connections
):
    url = f"{SCENARIO_VERSION}/1"
    async with client() as api:
        # An invalid policy must be rejected before resolving this unpublished reference.
        ref = await _scenario_asset(api, "create", 1, publish=False)
        invalid_drafts = [
            {"mode": "serial", "steps": [{**ref, "on_failure": policy}]}
            for policy in (None, True, {}, "continue", "retry", "stop_run")
        ]
        invalid_drafts.append({"mode": "serial", "steps": [ref], "on_failure": "stop_transaction"})
        for draft in invalid_drafts:
            validation = await api.post(SCENARIO_VALIDATION, headers=AUTH, json=draft)
            saved = await api.put(url, headers=AUTH, json=draft)
            for response in (validation, saved):
                assert response.status_code == 422
                assert response.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_INVALID"}}
        assert (await api.get(url, headers=AUTH)).status_code == 404


async def test_serial_scenario_legacy_failure_default_preserves_stored_digest(
    storage, forbid_target_connections
):
    url = f"{SCENARIO_VERSION}/1"
    async with client() as api:
        first = await _scenario_asset(api, "create", 1)
        second = await _scenario_asset(api, "query", 1)
    legacy = {"mode": "serial", "steps": [first, second]}
    content = json.dumps(legacy, sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(content).hexdigest()
    version_rows = SQLiteVersionRows if isinstance(storage, Path) else PostgresVersionRows
    rows = version_rows(storage, VersionTable.HTTP_SCENARIO_DRAFT)
    key = ("p1", "checkout", "1")
    assert rows.insert(key, (digest, content)) is None
    explicit = {
        "mode": "serial",
        "steps": [{**step, "on_failure": "stop_transaction"} for step in legacy["steps"]],
    }

    async with client() as restarted:
        loaded = await restarted.get(url, headers=AUTH)
        assert loaded.status_code == 200
        assert loaded.json()["draft"] == explicit
        assert loaded.json()["content_sha256"] == digest
        for draft in (legacy, explicit):
            retry = await restarted.put(url, headers=AUTH, json=draft)
            assert retry.status_code == 200
            assert retry.json() == loaded.json()
        reordered = {**explicit, "steps": list(reversed(explicit["steps"]))}
        conflict = await restarted.put(url, headers=AUTH, json=reordered)
        assert conflict.status_code == 409
    assert rows.select(key) == (digest, content)


async def test_serial_scenario_saved_version_survives_asset_update_and_restart(
    storage, forbid_target_connections
):
    version = 10**127
    url = f"{SCENARIO_VERSION}/{version}"
    async with client() as api:
        first = await _scenario_asset(api, "create", 1)
        second = await _scenario_asset(api, "query", 1)
        draft = {"mode": "serial", "steps": [second, first, second]}
        written = await api.put(url, headers=AUTH, json=draft)
        assert written.status_code == 200
        assert written.headers["cache-control"] == "no-store"
        expected = {
            "mode": "serial",
            "steps": [{**step, "on_failure": "stop_transaction"} for step in draft["steps"]],
        }
        canonical = json.dumps(
            expected, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()
        assert written.json() == {
            "project_id": "p1",
            "scenario_id": "checkout",
            "version": version,
            "status": "draft",
            "content_sha256": hashlib.sha256(canonical).hexdigest(),
            "draft": expected,
        }
        newer = await _scenario_asset(api, "create", 2)
        assert newer["content_sha256"] != first["content_sha256"]
        new_draft = {
            "mode": "serial",
            "steps": [
                {**step, "on_failure": "stop_transaction"} for step in (second, newer, second)
            ],
        }
        validated = await api.post(SCENARIO_VALIDATION, headers=AUTH, json=new_draft)
        assert validated.status_code == 200
        assert validated.json() == new_draft
        newer_url = f"{SCENARIO_VERSION}/{version + 1}"
        assert (await api.put(newer_url, headers=AUTH, json=new_draft)).status_code == 200

    async with client() as restarted:
        loaded = await restarted.get(url, headers=AUTH)
        assert loaded.status_code == 200
        assert loaded.headers["cache-control"] == "no-store"
        assert loaded.json() == written.json()
        assert (await restarted.get(newer_url, headers=AUTH)).json()["draft"] == new_draft
        for resubmitted in (draft, expected):
            retry = await restarted.put(url, headers=AUTH, json=resubmitted)
            assert retry.status_code == 200
            assert retry.json() == written.json()
        reordered = {**draft, "steps": [first, second, second]}
        conflict = await restarted.put(url, headers=AUTH, json=reordered)
        assert conflict.status_code == 409
        assert conflict.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_VERSION_CONFLICT"}}
        assert (await restarted.get(url, headers=AUTH)).json() == written.json()


async def test_serial_scenario_save_rejects_invalid_refs_and_isolates_projects(
    storage, forbid_target_connections
):
    async def unread_body():
        pytest.fail("unauthorized scenario save read the request body")
        yield b"{}"

    url = f"{SCENARIO_VERSION}/1"
    other_url = url.replace("/p1/", "/p2/")
    async with client() as api:
        valid = await _scenario_asset(api, "create", 1)
        unpublished = await _scenario_asset(api, "query", 1, publish=False)
        foreign = await _scenario_asset(api, "create", 1, project="p2")
        mismatch = {**valid, "content_sha256": "0" * 64}
        for headers, status in (
            ({}, 401),
            ({"Authorization": f"Bearer {VIEWER}"}, 403),
            (OTHER_AUTH, 403),
        ):
            assert (await api.get(url, headers=headers)).status_code == status
            result = await api.put(
                url, headers={**headers, "Content-Type": "application/json"}, content=unread_body()
            )
            assert result.status_code == status

        for steps, status, code in (
            ([unpublished, foreign], 422, "HTTP_SCENARIO_DRAFT_INVALID"),
            ([valid, unpublished], 404, "HTTP_REQUEST_DRAFT_PUBLICATION_NOT_FOUND"),
            ([valid, mismatch], 409, "HTTP_REQUEST_DRAFT_REF_MISMATCH"),
        ):
            result = await api.put(url, headers=AUTH, json={"mode": "serial", "steps": steps})
            assert result.status_code == status
            assert result.json() == {"detail": {"code": code}}
            missing = await api.get(url, headers=AUTH)
            assert missing.status_code == 404
            assert missing.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_VERSION_NOT_FOUND"}}

        invalid_key = await api.get(f"{SCENARIO_VERSION}/01", headers=AUTH)
        assert invalid_key.status_code == 422
        assert invalid_key.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_INVALID"}}
        draft = {"mode": "serial", "steps": [{**valid, "on_failure": "stop_transaction"}]}
        other_draft = {"mode": "serial", "steps": [{**foreign, "on_failure": "stop_transaction"}]}
        assert (await api.put(url, headers=AUTH, json=draft)).status_code == 200
        assert (await api.get(other_url, headers=OTHER_AUTH)).status_code == 404
        assert (await api.put(other_url, headers=OTHER_AUTH, json=other_draft)).status_code == 200
        assert (await api.get(other_url, headers=AUTH)).status_code == 403
        assert (await api.get(url, headers=AUTH)).json()["draft"] == draft
        assert (await api.get(other_url, headers=OTHER_AUTH)).json()["draft"] == other_draft


async def test_serial_scenario_concurrent_saves_preserve_one_complete_version(
    storage, forbid_target_connections
):
    url = f"{SCENARIO_VERSION}/1"
    async with client() as first, client() as second:
        create = {**await _scenario_asset(first, "create", 1), "on_failure": "stop_transaction"}
        query = {**await _scenario_asset(first, "query", 1), "on_failure": "stop_transaction"}
        candidates = (
            {"mode": "serial", "steps": [create, query]},
            {"mode": "serial", "steps": [query, create]},
        )
        writes = await asyncio.gather(
            first.put(url, headers=AUTH, json=candidates[0]),
            second.put(url, headers=AUTH, json=candidates[1]),
        )
        assert sorted(write.status_code for write in writes) == [200, 409]
        winner = next(write.json() for write in writes if write.status_code == 200)
        assert winner["draft"] in candidates
        assert (await second.get(url, headers=AUTH)).json() == winner

    connect = sqlite3.connect if isinstance(storage, Path) else psycopg.connect
    with connect(storage) as db:
        assert db.execute("SELECT COUNT(*) FROM http_scenario_draft_versions").fetchone() == (1,)
        assert db.execute("SELECT COUNT(*) FROM http_draft_versions").fetchone() == (2,)
        assert db.execute("SELECT COUNT(*) FROM http_api_publications").fetchone() == (2,)


async def test_serial_scenario_snapshot_binds_steps_and_draft_version(
    storage, forbid_target_connections
):
    version = 10**127
    url = f"{SCENARIO_VERSION}/{version}"
    async with client() as api:
        first = await _scenario_asset(api, "create", 1)
        second = await _scenario_asset(api, "query", 1)
        draft = {"mode": "serial", "steps": [second, first, second]}
        saved = await api.put(url, headers=AUTH, json=draft)
        assert saved.status_code == 200
        digest = {"content_sha256": saved.json()["content_sha256"]}
        response = await api.get(f"{url}/snapshot", headers=AUTH, params=digest)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        result = response.json()
        payload = result["payload"]
        expected = []
        for ref in (second, first, second):
            request_id = ref["request_id"]
            step = await api.get(
                f"{PROJECT}/apis/{request_id}/versions/1/publication/snapshot",
                headers=AUTH,
                params={"content_sha256": ref["content_sha256"]},
            )
            assert step.status_code == 200
            assert step.json()["payload"]["publication"] == ref
            expected.append({"on_failure": "stop_transaction", "snapshot": step.json()})
        assert payload == {
            "project_id": "p1",
            "scenario_id": "checkout",
            "version": version,
            **digest,
            "mode": "serial",
            "steps": expected,
        }
        assert result["schema_version"] == 1
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        assert result["digest"] == hashlib.sha256(encoded.encode()).hexdigest()
        assert (
            SerialHttpScenarioSnapshot.model_validate_json(response.content).digest
            == result["digest"]
        )
        reordered = {**payload, "steps": [expected[1], expected[0], expected[2]]}
        for tampered in (reordered, {**payload, "scenario_id": "returns"}):
            with pytest.raises(ValueError, match="scenario snapshot digest mismatch"):
                SerialHttpScenarioSnapshot.model_validate({**result, "payload": tampered})

        for other_url in (
            f"{SCENARIO_VERSION}/{version + 1}",
            url.replace("/checkout/", "/returns/"),
        ):
            same = await api.put(other_url, headers=AUTH, json=draft)
            assert same.status_code == 200
            assert same.json()["content_sha256"] == digest["content_sha256"]
            snapshot = await api.get(f"{other_url}/snapshot", headers=AUTH, params=digest)
            assert snapshot.status_code == 200
            assert snapshot.json()["digest"] != result["digest"]

        newer = await _scenario_asset(api, "create", 2)
        new_draft = {"mode": "serial", "steps": [newer, second, second]}
        updated = await api.put(f"{SCENARIO_VERSION}/{version + 2}", headers=AUTH, json=new_draft)
        assert updated.status_code == 200
        assert updated.json()["content_sha256"] != digest["content_sha256"]

    version_rows = SQLiteVersionRows if isinstance(storage, Path) else PostgresVersionRows
    drafts = version_rows(storage, VersionTable.HTTP_SCENARIO_DRAFT)
    legacy_key = ("p1", "checkout", "1")
    legacy_body = json.dumps(draft, sort_keys=True, separators=(",", ":")).encode()
    legacy_digest = hashlib.sha256(legacy_body).hexdigest()
    assert drafts.insert(legacy_key, (legacy_digest, legacy_body)) is None
    async with client() as restarted:
        old = await restarted.get(f"{url}/snapshot", headers=AUTH, params=digest)
        assert old.content == response.content
        legacy = await restarted.get(
            f"{SCENARIO_VERSION}/1/snapshot",
            headers=AUTH,
            params={"content_sha256": legacy_digest},
        )
        assert legacy.status_code == 200
        assert legacy.json()["payload"] == {
            **payload,
            "version": 1,
            "content_sha256": legacy_digest,
        }
    assert drafts.select(legacy_key) == (legacy_digest, legacy_body)


async def test_serial_scenario_snapshot_rejects_unauthorized_and_invalid_digest(
    storage, forbid_target_connections
):
    url = f"{SCENARIO_VERSION}/1"
    async with client() as api:
        ref = await _scenario_asset(api, "create", 1)
        saved = await api.put(url, headers=AUTH, json={"mode": "serial", "steps": [ref]})
        assert saved.status_code == 200
        digest = {"content_sha256": saved.json()["content_sha256"]}
        snapshot_url = f"{url}/snapshot"
        for headers, status, code in (
            ({}, 401, "AUTHENTICATION_REQUIRED"),
            ({"Authorization": f"Bearer {VIEWER}"}, 403, "PERMISSION_DENIED"),
            (OTHER_AUTH, 403, "PERMISSION_DENIED"),
        ):
            denied = await api.get(snapshot_url, headers=headers)
            assert denied.status_code == status
            assert denied.json() == {"detail": {"code": code}}
        for params in ({}, {"content_sha256": "private-marker"}, list(digest.items()) * 2):
            invalid = await api.get(snapshot_url, headers=AUTH, params=params)
            assert invalid.status_code == 422
            assert invalid.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_INVALID"}}

        wrong = await api.get(snapshot_url, headers=AUTH, params={"content_sha256": "0" * 64})
        assert wrong.status_code == 409
        assert wrong.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_REF_MISMATCH"}}
        malformed = await api.get(f"{SCENARIO_VERSION}/01/snapshot", headers=AUTH, params=digest)
        assert malformed.status_code == 422
        assert malformed.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_INVALID"}}
        for missing_url, headers in (
            (snapshot_url.replace("/p1/", "/p2/"), OTHER_AUTH),
            (f"{SCENARIO_VERSION}/2/snapshot", AUTH),
        ):
            missing = await api.get(missing_url, headers=headers, params=digest)
            assert missing.status_code == 404
            assert missing.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_VERSION_NOT_FOUND"}}


@pytest.mark.parametrize(
    ("problem", "status", "code"),
    [
        ("draft-digest", 500, "HTTP_SCENARIO_DRAFT_VERSION_CORRUPT"),
        ("cross-project", 500, "HTTP_SCENARIO_DRAFT_VERSION_CORRUPT"),
        ("unpublished", 404, "HTTP_REQUEST_DRAFT_PUBLICATION_NOT_FOUND"),
        ("step-digest", 409, "HTTP_REQUEST_DRAFT_REF_MISMATCH"),
        ("publication-corrupt", 500, "HTTP_REQUEST_DRAFT_VERSION_CORRUPT"),
    ],
)
async def test_serial_scenario_snapshot_rejects_abnormal_references_without_writes(
    storage, forbid_target_connections, problem, status, code
):
    async with client() as api:
        valid = await _scenario_asset(api, "create", 1)
        abnormal = await _scenario_asset(
            api,
            "query",
            1,
            project="p2" if problem == "cross-project" else "p1",
            publish=problem != "unpublished",
        )
        if problem == "step-digest":
            abnormal["content_sha256"] = "0" * 64
        draft = {"mode": "serial", "steps": [valid, abnormal]}
        body = json.dumps(draft, sort_keys=True, separators=(",", ":")).encode()
        digest = "0" * 64 if problem == "draft-digest" else hashlib.sha256(body).hexdigest()
        version_rows = SQLiteVersionRows if isinstance(storage, Path) else PostgresVersionRows
        drafts = version_rows(storage, VersionTable.HTTP_SCENARIO_DRAFT)
        key = ("p1", "checkout", "1")
        assert drafts.insert(key, (digest, body)) is None

        connect = sqlite3.connect if isinstance(storage, Path) else psycopg.connect
        if problem == "publication-corrupt":
            with connect(storage) as db:
                db.execute(
                    "UPDATE http_api_publications SET content = 'bad' WHERE request_id = 'query'"
                )

        def stored_versions():
            with connect(storage) as db:
                return [
                    db.execute(
                        f"SELECT * FROM {table} ORDER BY project_id, {id_column}, version"
                    ).fetchall()
                    for table, id_column in (
                        ("http_scenario_draft_versions", "scenario_id"),
                        ("http_draft_versions", "request_id"),
                        ("http_api_publications", "request_id"),
                    )
                ]

        before = stored_versions()
        response = await api.get(
            f"{SCENARIO_VERSION}/1/snapshot", headers=AUTH, params={"content_sha256": digest}
        )
        assert response.status_code == status
        assert response.json() == {"detail": {"code": code}}
        assert stored_versions() == before


async def test_serial_scenario_variables_round_trip(storage, forbid_target_connections):
    url = f"{SCENARIO_VERSION}/7"
    async with client() as api:
        produce = await _scenario_asset(api, "produce", 1)
        consume = await _scenario_asset(api, "consume", 2)
        draft = {
            "mode": "serial",
            "steps": [
                {
                    **produce,
                    "on_failure": "stop_transaction",
                    "extract": {"sample_id": "$.data.id"},
                },
                {
                    **consume,
                    "on_failure": "stop_transaction",
                    "variables": {"id": "${txn.sample_id}"},
                },
            ],
        }
        validated = await api.post(SCENARIO_VALIDATION, headers=AUTH, json=draft)
        assert validated.status_code == 200
        assert validated.json() == draft
        saved = await api.put(url, headers=AUTH, json=draft)
        assert saved.status_code == 200
        params = {"content_sha256": saved.json()["content_sha256"]}
        encoded = json.dumps(draft, sort_keys=True, separators=(",", ":")).encode()
        assert params["content_sha256"] == hashlib.sha256(encoded).hexdigest()
        changed = {
            **draft,
            "steps": [{**draft["steps"][0], "extract": {"sample_id": "$.id"}}, draft["steps"][1]],
        }
        assert (await api.put(url, headers=AUTH, json=changed)).status_code == 409

    async with client() as restarted:
        assert (await restarted.get(url, headers=AUTH)).json() == saved.json()
        assert (await restarted.put(url, headers=AUTH, json=draft)).json() == saved.json()
        snapshot = await restarted.get(f"{url}/snapshot", headers=AUTH, params=params)
        assert snapshot.status_code == 200
        result = snapshot.json()
        assert (
            SerialHttpScenarioSnapshot.model_validate_json(snapshot.content).digest
            == result["digest"]
        )
        steps = result["payload"]["steps"]
        assert steps[0]["extract"] == draft["steps"][0]["extract"]
        assert steps[1]["variables"] == draft["steps"][1]["variables"]
        assert [step["snapshot"]["payload"]["publication"] for step in steps] == [produce, consume]

        steps[0]["extract"]["sample_id"] = "$.id"
        with pytest.raises(ValueError, match="scenario snapshot digest mismatch"):
            SerialHttpScenarioSnapshot.model_validate(result)
        steps.reverse()
        encoded = json.dumps(result["payload"], sort_keys=True, separators=(",", ":")).encode()
        result["digest"] = hashlib.sha256(encoded).hexdigest()
        with pytest.raises(ValueError, match="earlier step"):
            SerialHttpScenarioSnapshot.model_validate(result)


async def test_serial_scenario_rejects_unbound_variables(storage, forbid_target_connections):
    url = f"{SCENARIO_VERSION}/8"
    async with client() as api:
        ref = await _scenario_asset(api, "sample", 1)
        declared = {**ref, "extract": {"sample_id": "$.data.id"}}
        referenced = {**ref, "variables": {"id": "${txn.sample_id}"}}
        for steps in (
            [referenced],
            [referenced, declared],
            [{**declared, "variables": referenced["variables"]}],
            [declared, {**ref, "variables": {"id": "${txn.Sample_id}"}}],
            [declared, {**ref, "variables": {"id": "prefix-${txn.sample_id}"}}],
            [{**ref, "extract": {"sample-id": "$.data.id"}}],
            [{**ref, "extract": {"sample_id": " "}}],
            [{**ref, "variables": None}],
        ):
            draft = {"mode": "serial", "steps": steps}
            for method, path in (
                ("POST", SCENARIO_VALIDATION),
                ("PUT", url),
            ):
                rejected = await api.request(method, path, headers=AUTH, json=draft)
                assert rejected.status_code == 422
                assert rejected.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_INVALID"}}
            assert (await api.get(url, headers=AUTH)).status_code == 404

        no_variables = {"mode": "serial", "steps": [ref]}
        saved = await api.put(url, headers=AUTH, json=no_variables)
        assert saved.status_code == 200
        empty = {"mode": "serial", "steps": [{**ref, "extract": {}, "variables": {}}]}
        retry = await api.put(url, headers=AUTH, json=empty)
        assert retry.status_code == 200
        assert retry.content == saved.content


@pytest.mark.parametrize(
    ("selector", "succeeded", "body", "error"),
    [
        ("$.data.id", True, b'{"data":{"id":0}}', None),
        ("$.data.id", True, b'{"data":{"id":false}}', None),
        ("$.data.id", True, b'{"data":{"id":""}}', None),
        ("$.data.id", True, b'{"data":{"id":{"label":"synthetic-marker"}}}', None),
        ("$.data.id", False, b'{"data":{"id":"synthetic-marker"}}', "SERIAL_STEP_FAILED"),
        ("$.data.id", True, None, "SERIAL_EXTRACT_BODY_INVALID"),
        ("$.data.id", True, b'{"data":"synthetic-marker"', "SERIAL_EXTRACT_BODY_INVALID"),
        ("$.data.id", True, b'{"data":{"other":"synthetic-marker"}}', "SERIAL_VARIABLE_MISSING"),
        ("$.data.id", True, b'{"data":{"id":null}}', "SERIAL_VARIABLE_MISSING"),
        ("$.data.id", True, b'{"data":["synthetic-marker"]}', "SERIAL_VARIABLE_MISSING"),
        (
            "$.data[0]",
            True,
            b'{"data":["synthetic-marker"]}',
            "SERIAL_EXTRACT_SELECTOR_UNSUPPORTED",
        ),
    ],
    ids=[
        "zero",
        "false",
        "empty-string",
        "object",
        "stop-transaction",
        "no-body",
        "malformed-json",
        "missing-key",
        "null",
        "non-object",
        "unsupported-selector",
    ],
)
async def test_prepare_next_serial_step_from_saved_snapshot(
    storage, forbid_target_connections, selector, succeeded, body, error
):
    url = f"{SCENARIO_VERSION}/9"
    async with client() as api:
        produce = await _scenario_asset(api, "produce", 1)
        consume = await _scenario_asset(api, "consume", 1)
        draft = {
            "mode": "serial",
            "steps": [
                {**produce, "extract": {"sample_id": selector, "unused": "$.data"}},
                {**consume, "variables": {"id": "${txn.sample_id}"}},
                consume,
            ],
        }
        saved = await api.put(url, headers=AUTH, json=draft)
        assert saved.status_code == 200
        params = {"content_sha256": saved.json()["content_sha256"]}
    async with client() as restarted:
        result = await restarted.get(f"{url}/snapshot", headers=AUTH, params=params)
        assert result.status_code == 200
        snapshot = SerialHttpScenarioSnapshot.model_validate_json(result.content)

    first = prepare_next_serial_step(snapshot, ())
    assert first.snapshot.payload.publication.model_dump() == produce
    assert first.parameters == {}
    previous = SerialHttpStepResponse(succeeded=succeeded, body=body)
    assert "synthetic-marker" not in repr(previous)
    empty = SerialHttpStepResponse(succeeded=True)
    if error:
        # A later synthetic success cannot bypass a failed prefix, even for a step with no inputs.
        for prefix in ((previous,), (previous, empty)):
            with pytest.raises(PreparationError) as stopped:
                prepare_next_serial_step(snapshot, prefix)
            assert str(stopped.value) == error
    else:
        prepared = prepare_next_serial_step(snapshot, (previous,))
        assert prepared.snapshot.payload.publication.model_dump() == consume
        value = json.loads(body)["data"]["id"]
        assert prepared.parameters == {"id": value}
        assert type(prepared.parameters["id"]) is type(value)
        assert "synthetic-marker" not in repr(prepared)
        assert prepare_next_serial_step(snapshot, (previous, empty)).parameters == {}
        assert prepare_next_serial_step(snapshot, (previous, empty, empty)) is None
        with pytest.raises(PreparationError, match="^SERIAL_RESPONSE_PREFIX_INVALID$"):
            prepare_next_serial_step(snapshot, (previous, empty, empty, empty))
    assert (
        snapshot.model_dump_json()
        == SerialHttpScenarioSnapshot.model_validate_json(result.content).model_dump_json()
    )


async def test_serial_scenario_pins_query_bindings(storage, forbid_target_connections, monkeypatch):
    url = f"{SCENARIO_VERSION}/11"
    legacy_url = f"{SCENARIO_VERSION}/12"
    async with client() as api:
        produce = await _scenario_asset(api, "produce", 1, query=[("source", "fixed")])
        consume = await _scenario_asset(
            api,
            "consume",
            2,
            query=[("id", "old"), ("alternate", "old"), ("repeat", "x"), ("repeat", "y")],
        )
        first = {**produce, "extract": {"sample": "$.id"}}
        second = {**consume, "variables": {"sample": "${txn.sample}"}}
        bindings = {"sample": "id"}
        draft = {
            "mode": "serial",
            "steps": [first, {**second, "query_bindings": bindings}],
        }
        for steps in (
            [{**second, "query_bindings": bindings}, first],
            [first, {**second, "query_bindings": {"unknown": "id"}}],
            [first, {**second, "query_bindings": {"sample": "repeat"}}],
            [first, {**second, "query_bindings": {"sample": "ID"}}],
            [first, {**second, "query_bindings": None}],
            [
                first,
                {
                    **second,
                    "variables": {**second["variables"], "other": "${txn.sample}"},
                    "query_bindings": {**bindings, "other": "id"},
                },
            ],
        ):
            invalid = {**draft, "steps": steps}
            for method, path in (("POST", SCENARIO_VALIDATION), ("PUT", url)):
                rejected = await api.request(method, path, headers=AUTH, json=invalid)
                assert rejected.status_code == 422
                assert rejected.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_INVALID"}}
        assert (await api.get(url, headers=AUTH)).status_code == 404

        validated = await api.post(SCENARIO_VALIDATION, headers=AUTH, json=draft)
        assert validated.status_code == 200
        saved = await api.put(url, headers=AUTH, json=draft)
        assert saved.status_code == 200
        assert validated.json() == saved.json()["draft"]
        assert saved.json()["draft"]["steps"][1]["query_bindings"] == bindings
        encoded = json.dumps(saved.json()["draft"], sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        assert saved.json()["content_sha256"] == digest
        changed = {**draft, "steps": [first, {**second, "query_bindings": {"sample": "alternate"}}]}
        conflict = await api.put(url, headers=AUTH, json=changed)
        assert conflict.status_code == 409
        assert conflict.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_VERSION_CONFLICT"}}

        legacy_draft = {**draft, "steps": [first, second]}
        legacy = await api.put(legacy_url, headers=AUTH, json=legacy_draft)
        assert legacy.status_code == 200
        legacy_digest = legacy.json()["content_sha256"]
        assert legacy_digest != digest
        legacy_encoded = json.dumps(legacy.json()["draft"], sort_keys=True, separators=(",", ":"))
        assert legacy_digest == hashlib.sha256(legacy_encoded.encode()).hexdigest()

    async with client() as restarted:
        assert (await restarted.get(url, headers=AUTH)).content == saved.content
        assert (await restarted.put(url, headers=AUTH, json=draft)).content == saved.content
        result = await restarted.get(
            f"{url}/snapshot", headers=AUTH, params={"content_sha256": digest}
        )
        assert result.status_code == 200
        snapshot = SerialHttpScenarioSnapshot.model_validate_json(result.content)
        assert snapshot.payload.steps[1].query_bindings == bindings

        empty = {**draft, "steps": [first, {**second, "query_bindings": {}}]}
        assert (await restarted.get(legacy_url, headers=AUTH)).content == legacy.content
        assert (await restarted.put(legacy_url, headers=AUTH, json=empty)).content == legacy.content
        legacy_result = await restarted.get(
            f"{legacy_url}/snapshot", headers=AUTH, params={"content_sha256": legacy_digest}
        )
        assert legacy_result.status_code == 200
        assert "query_bindings" not in legacy_result.json()["payload"]["steps"][1]
        legacy_snapshot = SerialHttpScenarioSnapshot.model_validate_json(legacy_result.content)

    original = snapshot.model_dump_json()
    first_step = prepare_next_serial_step(snapshot, ())
    first_request = scenarios.prepare_serial_http_request(first_step)
    assert first_step.snapshot.payload.publication.model_dump() == produce
    assert first_request.url == "https://example.invalid/v1?source=fixed"

    body = b'{"id":"synthetic-marker &https://override.invalid/","unused":"discard-marker"}'
    responses = (SerialHttpStepResponse(True, body),)
    prepared = prepare_next_serial_step(snapshot, responses)
    legacy_step = prepare_next_serial_step(legacy_snapshot, responses)
    request = scenarios.prepare_serial_http_request(prepared)
    assert prepared.snapshot.payload.publication.model_dump() == consume
    assert request == replace(
        prepare_request(prepared.snapshot, {}),
        url="https://example.invalid/v2?id=synthetic-marker+%26https%3A%2F%2Foverride.invalid%2F"
        "&alternate=old&repeat=x&repeat=y",
    )
    assert "discard-marker" not in request.url
    for value in (responses, prepared, request):
        assert "synthetic-marker" not in repr(value)
        assert "discard-marker" not in repr(value)
    assert prepare_next_serial_step(snapshot, (*responses, SerialHttpStepResponse(True))) is None
    assert request == scenarios.prepare_serial_http_request(prepared, query_bindings=bindings)
    assert request == scenarios.prepare_serial_http_request(legacy_step, query_bindings=bindings)
    with pytest.raises(PreparationError, match="^SERIAL_QUERY_BINDINGS_INVALID$"):
        scenarios.prepare_serial_http_request(prepared, query_bindings={"sample": "alternate"})

    def unexpected_render(*args, **kwargs):
        pytest.fail("failed response prefix reached request rendering")

    monkeypatch.setattr(scenarios, "prepare_request", unexpected_render)
    for response, error in (
        (SerialHttpStepResponse(False, body), "SERIAL_STEP_FAILED"),
        (SerialHttpStepResponse(True, b'{"unused":"discard-marker"}'), "SERIAL_VARIABLE_MISSING"),
        (SerialHttpStepResponse(True, b'{"id":null}'), "SERIAL_VARIABLE_MISSING"),
        (SerialHttpStepResponse(True, b'{"id":"synthetic-marker"'), "SERIAL_EXTRACT_BODY_INVALID"),
    ):
        with pytest.raises(PreparationError, match=f"^{error}$"):
            scenarios.prepare_serial_http_request(prepare_next_serial_step(snapshot, (response,)))
    assert snapshot.model_dump_json() == original

    tampered = result.json()
    tampered["payload"]["steps"][1]["query_bindings"]["sample"] = "alternate"
    with pytest.raises(ValueError, match="scenario snapshot digest mismatch"):
        SerialHttpScenarioSnapshot.model_validate(tampered)
    tampered["payload"]["steps"][1]["query_bindings"]["sample"] = "repeat"
    encoded = json.dumps(tampered["payload"], sort_keys=True, separators=(",", ":"))
    tampered["digest"] = hashlib.sha256(encoded.encode()).hexdigest()
    with pytest.raises(ValueError, match="QUERY_BINDING_INVALID"):
        SerialHttpScenarioSnapshot.model_validate(tampered)


async def test_serial_scenario_pins_and_checks_offline_status(
    storage, forbid_target_connections, monkeypatch
):
    url = f"{SCENARIO_VERSION}/13"
    legacy_url = f"{SCENARIO_VERSION}/14"
    async with client() as api:
        produce = await _scenario_asset(api, "produce", 1)
        consume = await _scenario_asset(api, "consume", 1, query=[("id", "old")])
        first = {**produce, "extract": {"sample": "$.id"}}
        second = {
            **consume,
            "variables": {"sample": "${txn.sample}"},
            "query_bindings": {"sample": "id"},
        }
        legacy_draft = {"mode": "serial", "steps": [first, second]}
        legacy = await api.put(legacy_url, headers=AUTH, json=legacy_draft)
        assert legacy.status_code == 200
        draft = {
            "mode": "serial",
            "steps": [{**first, "expected_status": 201}, {**second, "expected_status": 204}],
        }
        validated = await api.post(SCENARIO_VALIDATION, headers=AUTH, json=draft)
        assert validated.status_code == 200
        saved = await api.put(url, headers=AUTH, json=draft)
        assert saved.status_code == 200
        assert validated.json() == saved.json()["draft"]
        assert [step["expected_status"] for step in validated.json()["steps"]] == [201, 204]
        assert saved.json()["content_sha256"] != legacy.json()["content_sha256"]
        changed = {**draft, "steps": [{**first, "expected_status": 200}, draft["steps"][1]]}
        assert (await api.put(url, headers=AUTH, json=changed)).status_code == 409

    async with client() as restarted:
        assert (await restarted.put(url, headers=AUTH, json=draft)).content == saved.content
        assert (
            await restarted.put(legacy_url, headers=AUTH, json=legacy_draft)
        ).content == legacy.content
        snapshots = []
        for path, version in ((url, saved), (legacy_url, legacy)):
            result = await restarted.get(
                f"{path}/snapshot",
                headers=AUTH,
                params={"content_sha256": version.json()["content_sha256"]},
            )
            assert result.status_code == 200
            snapshots.append(SerialHttpScenarioSnapshot.model_validate_json(result.content))
    snapshot, legacy_snapshot = snapshots
    assert [step.expected_status for step in snapshot.payload.steps] == [201, 204]
    assert all(
        "expected_status" not in step
        for step in legacy_snapshot.payload.model_dump(mode="json")["steps"]
    )
    tampered = snapshot.model_dump(mode="json")
    tampered["payload"]["steps"][0]["expected_status"] = 200
    with pytest.raises(ValueError, match="scenario snapshot digest mismatch"):
        SerialHttpScenarioSnapshot.model_validate(tampered)

    body = b'{"id":"synthetic-marker"}'
    matched = SerialHttpStepResponse(True, body, status_code=201)
    prepared = prepare_next_serial_step(snapshot, (matched,))
    assert scenarios.prepare_serial_http_request(prepared).url == (
        "https://example.invalid/v1?id=synthetic-marker"
    )
    assert prepare_next_serial_step(legacy_snapshot, (SerialHttpStepResponse(True, body),))
    assert (
        prepare_next_serial_step(snapshot, (matched, SerialHttpStepResponse(True, status_code=204)))
        is None
    )

    def unexpected_work(*args, **kwargs):
        pytest.fail("failed status assertion reached body parsing or request rendering")

    with monkeypatch.context() as patch:
        patch.setattr(scenarios, "strict_json", unexpected_work)
        patch.setattr(scenarios, "prepare_request", unexpected_work)
        for response in (
            SerialHttpStepResponse(True, body, status_code=200),
            SerialHttpStepResponse(True, body),
            SerialHttpStepResponse(True, body, status_code=201.0),
            SerialHttpStepResponse(False, body, status_code=201),
        ):
            with pytest.raises(PreparationError, match="^SERIAL_STEP_FAILED$"):
                scenarios.prepare_serial_http_request(
                    prepare_next_serial_step(snapshot, (response,))
                )
        with pytest.raises(PreparationError, match="^SERIAL_STEP_FAILED$"):
            prepare_next_serial_step(
                snapshot,
                (
                    SerialHttpStepResponse(True, status_code=500),
                    SerialHttpStepResponse(True, status_code=204),
                ),
            )
    with pytest.raises(PreparationError, match="^SERIAL_STEP_FAILED$"):
        prepare_next_serial_step(snapshot, (matched, SerialHttpStepResponse(True, status_code=200)))


async def test_serial_scenario_rejects_invalid_expected_status(storage, forbid_target_connections):
    url = f"{SCENARIO_VERSION}/15"
    async with client() as api:
        ref = await _scenario_asset(api, "sample", 1)
        for invalid in (99, 600, True, 200.0, "200", None, {"equals": 200}):
            draft = {"mode": "serial", "steps": [{**ref, "expected_status": invalid}]}
            for method, path in (("POST", SCENARIO_VALIDATION), ("PUT", url)):
                rejected = await api.request(method, path, headers=AUTH, json=draft)
                assert rejected.status_code == 422
                assert rejected.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_INVALID"}}
        assert (await api.get(url, headers=AUTH)).status_code == 404


async def test_prepare_serial_http_request_from_saved_snapshot(storage, forbid_target_connections):
    url = f"{SCENARIO_VERSION}/10"
    async with client() as api:
        produce = await _scenario_asset(api, "produce", 1)
        consume = await _scenario_asset(
            api,
            "consume",
            2,
            query=[("id", "old /+"), ("enabled", "yes"), ("repeat", "a"), ("repeat", "b")],
        )
        draft = {
            "mode": "serial",
            "steps": [
                {**produce, "extract": {"sample": "$.id", "flag": "$.enabled"}},
                {**consume, "variables": {"renamed": "${txn.sample}", "flag": "${txn.flag}"}},
                consume,
            ],
        }
        saved = await api.put(url, headers=AUTH, json=draft)
        assert saved.status_code == 200
        params = {"content_sha256": saved.json()["content_sha256"]}
    async with client() as restarted:
        result = await restarted.get(f"{url}/snapshot", headers=AUTH, params=params)
        assert result.status_code == 200
        snapshot = SerialHttpScenarioSnapshot.model_validate_json(result.content)

    response = SerialHttpStepResponse(True, b'{"id":"a &+=/${txn.flag}?#","enabled":false}')
    prepared = prepare_next_serial_step(snapshot, (response,))
    literal = prepare_next_serial_step(snapshot, (response, SerialHttpStepResponse(True)))
    before = snapshot.model_dump_json()
    legacy = scenarios.prepare_serial_http_request(literal)
    assert legacy == scenarios.prepare_serial_http_request(literal, query_bindings={})
    assert legacy == prepare_request(literal.snapshot, {})
    assert legacy.url == "https://example.invalid/v2?id=old+%2F%2B&enabled=yes&repeat=a&repeat=b"

    bindings = {"renamed": "id", "flag": "enabled"}
    request = scenarios.prepare_serial_http_request(prepared, query_bindings=bindings)
    assert request.url == (
        "https://example.invalid/v2?id=a+%26%2B%3D%2F%24%7Btxn.flag%7D%3F%23"
        "&enabled=false&repeat=a&repeat=b"
    )
    assert request == replace(legacy, url=request.url)
    assert "txn.flag" not in repr(request)

    for invalid in ({}, {"renamed": "id"}, {**bindings, "extra": "id"}, {**bindings, "flag": "id"}):
        with pytest.raises(PreparationError, match="^SERIAL_QUERY_BINDINGS_INVALID$"):
            scenarios.prepare_serial_http_request(prepared, query_bindings=invalid)

    for target in ("repeat", "missing", "base_url", "path", "authorization", "signer_ref"):
        with pytest.raises(PreparationError, match="^QUERY_BINDING_INVALID$"):
            scenarios.prepare_serial_http_request(
                prepared, query_bindings={**bindings, "renamed": target}
            )

    for body in (
        b'{"id":{"synthetic":"private"},"enabled":true}',
        rb'{"id":"\ud800","enabled":true}',
    ):
        invalid_value = SerialHttpStepResponse(True, body)
        with pytest.raises(PreparationError, match="^VARIABLE_TYPE$"):
            scenarios.prepare_serial_http_request(
                prepare_next_serial_step(snapshot, (invalid_value,)), query_bindings=bindings
            )
    assert snapshot.model_dump_json() == before


async def test_serial_scenario_pins_and_checks_offline_json_body(
    storage, forbid_target_connections, monkeypatch
):
    url = f"{SCENARIO_VERSION}/16"
    legacy_url = f"{SCENARIO_VERSION}/17"
    async with client() as api:
        produce = await _scenario_asset(api, "produce", 1)
        consume = await _scenario_asset(api, "consume", 1, query=[("id", "old")])
        first = {**produce, "expected_status": 201, "extract": {"sample": "$.id"}}
        second = {
            **consume,
            "variables": {"sample": "${txn.sample}"},
            "query_bindings": {"sample": "id"},
        }
        legacy_draft = {"mode": "serial", "steps": [first, second]}
        legacy = await api.put(legacy_url, headers=AUTH, json=legacy_draft)
        assert legacy.status_code == 200
        legacy_params = {"content_sha256": legacy.json()["content_sha256"]}
        legacy_result = await api.get(f"{legacy_url}/snapshot", headers=AUTH, params=legacy_params)
        assert legacy_result.status_code == 200

        body_assertion = {"path": "$.data.code", "equals": 1}
        final_assertion = {"path": "$.result", "equals": "expected-marker"}
        draft = {
            "mode": "serial",
            "steps": [
                {**first, "body_assertion": body_assertion},
                {**second, "body_assertion": final_assertion},
            ],
        }
        validated = await api.post(SCENARIO_VALIDATION, headers=AUTH, json=draft)
        assert validated.status_code == 200
        saved = await api.put(url, headers=AUTH, json=draft)
        assert saved.status_code == 200
        assert validated.json() == saved.json()["draft"]
        assert saved.json()["content_sha256"] != legacy_params["content_sha256"]
        for different_type in (True, 1.0, "1"):
            changed = {
                **draft,
                "steps": [
                    {**first, "body_assertion": {**body_assertion, "equals": different_type}},
                    draft["steps"][1],
                ],
            }
            assert (await api.put(url, headers=AUTH, json=changed)).status_code == 409

    async with client() as restarted:
        assert (await restarted.put(url, headers=AUTH, json=draft)).content == saved.content
        assert (await restarted.get(url, headers=AUTH)).content == saved.content
        legacy_again = await restarted.get(
            f"{legacy_url}/snapshot", headers=AUTH, params=legacy_params
        )
        assert legacy_again.content == legacy_result.content
        result = await restarted.get(
            f"{url}/snapshot",
            headers=AUTH,
            params={"content_sha256": saved.json()["content_sha256"]},
        )
        assert result.status_code == 200

    snapshot = SerialHttpScenarioSnapshot.model_validate_json(result.content)
    legacy_snapshot = SerialHttpScenarioSnapshot.model_validate_json(legacy_result.content)
    tampered = snapshot.model_dump(mode="json")
    assert [step["body_assertion"] for step in tampered["payload"]["steps"]] == [
        body_assertion,
        final_assertion,
    ]
    tampered["payload"]["steps"][0]["body_assertion"]["equals"] = True
    with pytest.raises(ValueError, match="scenario snapshot digest mismatch"):
        SerialHttpScenarioSnapshot.model_validate(tampered)

    matched = SerialHttpStepResponse(True, b'{"data":{"code":1},"id":"sample-id"}', 201)
    with monkeypatch.context() as patch:
        parsed = []
        parse = scenarios.strict_json

        def record_parse(body):
            parsed.append(body)
            return parse(body)

        patch.setattr(scenarios, "strict_json", record_parse)
        prepared = prepare_next_serial_step(snapshot, (matched,))
        assert len(parsed) == 1
    assert scenarios.prepare_serial_http_request(prepared).url == (
        "https://example.invalid/v1?id=sample-id"
    )
    assert (
        prepare_next_serial_step(
            legacy_snapshot, (SerialHttpStepResponse(True, b'{"id":"sample-id"}', 201),)
        ).parameters
        == prepared.parameters
    )
    assert (
        prepare_next_serial_step(
            snapshot, (matched, SerialHttpStepResponse(True, b'{"result":"expected-marker"}'))
        )
        is None
    )
    mismatch = SerialHttpStepResponse(True, b'{"result":"actual-marker"}')
    with pytest.raises(PreparationError, match="^SERIAL_STEP_FAILED$"):
        prepare_next_serial_step(snapshot, (matched, mismatch))
    assert "actual-marker" not in repr(mismatch)
    assert "expected-marker" not in repr(snapshot)

    def unexpected_work(*args, **kwargs):
        pytest.fail("failed body assertion reached extraction or request rendering")

    with monkeypatch.context() as patch:
        patch.setattr(scenarios, "_extract_value", unexpected_work)
        patch.setattr(scenarios, "prepare_request", unexpected_work)
        for body in (
            b'{"data":{"code":0},"id":"sample-id"}',
            b'{"data":{"code":true},"id":"sample-id"}',
            b'{"data":{"code":1.0},"id":"sample-id"}',
            b'{"data":{"code":"1"},"id":"sample-id"}',
            b'{"data":{"code":null},"id":"sample-id"}',
            b'{"data":[],"id":"sample-id"}',
            b'{"data":{},"id":"sample-id"}',
            b'{"data":{"code":1,"code":1}}',
            b'{"data":{"code":1},"other":1e999}',
            b"\xff",
            b"{",
            None,
        ):
            with pytest.raises(PreparationError, match="^SERIAL_STEP_FAILED$"):
                scenarios.prepare_serial_http_request(
                    prepare_next_serial_step(snapshot, (SerialHttpStepResponse(True, body, 201),))
                )


async def test_p05_prepares_one_fixed_json_body_field(storage, forbid_target_connections):
    legacy_url = f"{SCENARIO_VERSION}/20"
    bound_url = f"{SCENARIO_VERSION}/21"

    async def read_snapshot(api, url, saved):
        result = await api.get(
            f"{url}/snapshot",
            headers=AUTH,
            params={"content_sha256": saved.json()["content_sha256"]},
        )
        assert result.status_code == 200
        return result.content

    async with client() as api:
        source = await _scenario_asset(api, "body-source", 1)
        target = await _scenario_asset(
            api,
            "body-target",
            1,
            method="POST",
            path="/orders",
            query=(("fixed", "keep"),),
            body_json='{"order_id":"fixed","other":{"keep":true}}',
        )
        first = {**source, "extract": {"id": "$.data.id"}}
        legacy = await api.put(
            legacy_url, headers=AUTH, json={"mode": "serial", "steps": [first, target]}
        )
        assert legacy.status_code == 200
        old_snapshot = await read_snapshot(api, legacy_url, legacy)

        bound = {
            **target,
            "variables": {"order": "${txn.id}"},
            "body_bindings": {"order": "order_id"},
        }
        draft = {"mode": "serial", "steps": [first, bound]}
        saved = await api.put(bound_url, headers=AUTH, json=draft)
        assert saved.status_code == 200
        assert saved.json()["draft"]["steps"][1]["body_bindings"] == {"order": "order_id"}
        retry = await api.put(bound_url, headers=AUTH, json=draft)
        assert retry.content == saved.content
        for options in (
            {"body_bindings": {"order": "missing"}},
            {"body_bindings": {"order": "other"}},
            {"body_bindings": {"order": "other.keep"}},
            {"body_bindings": {"unknown": "order_id"}},
            {"body_bindings": {"order": "order_id", "second": "order_id"}},
            {"query_bindings": {"order": "fixed"}},
        ):
            invalid = {"mode": "serial", "steps": [first, {**bound, **options}]}
            rejected = await api.post(SCENARIO_VALIDATION, headers=AUTH, json=invalid)
            assert rejected.status_code == 422
            assert rejected.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_INVALID"}}

    async with client() as restarted:
        payload = await read_snapshot(restarted, bound_url, saved)
        assert await read_snapshot(restarted, legacy_url, legacy) == old_snapshot

    snapshot = SerialHttpScenarioSnapshot.model_validate_json(payload)
    original = prepare_request(snapshot.payload.steps[1].snapshot, {})
    marker = 'private-marker "${txn.literal}"'
    for scalar in (marker, False, 0, 1.25):
        response = SerialHttpStepResponse(True, json.dumps({"data": {"id": scalar}}).encode())
        prepared = prepare_next_serial_step(snapshot, (response,))
        assert prepared is not None
        request = scenarios.prepare_serial_http_request(prepared)
        body = json.loads(request.body)
        assert type(body["order_id"]) is type(scalar)
        assert body == {"order_id": scalar, "other": {"keep": True}}
        assert replace(request, body=original.body) == original
        assert all(
            "private-marker" not in repr(value) for value in (response, prepared, request, snapshot)
        )
        with pytest.raises(PreparationError, match="^SERIAL_QUERY_BINDINGS_INVALID$"):
            scenarios.prepare_serial_http_request(prepared, query_bindings={"order": "fixed"})

    for value in (b"{}", b"[]", b'"\\ud800"'):
        response = SerialHttpStepResponse(True, b'{"data":{"id":' + value + b"}}")
        with pytest.raises(PreparationError, match="^VARIABLE_TYPE$"):
            scenarios.prepare_serial_http_request(prepare_next_serial_step(snapshot, (response,)))
    old = SerialHttpScenarioSnapshot.model_validate_json(old_snapshot)
    prepared = prepare_next_serial_step(old, (SerialHttpStepResponse(True, b'{"data":{"id":1}}'),))
    assert scenarios.prepare_serial_http_request(prepared) == original


async def test_p05_prepares_only_the_fixed_synthetic_bearer(
    storage, forbid_target_connections, monkeypatch, caplog
):
    legacy_url = f"{SCENARIO_VERSION}/22"
    bound_url = f"{SCENARIO_VERSION}/23"
    marker = "p05-offline-fixture-only"

    async def read_snapshot(api, url, digest):
        response = await api.get(f"{url}/snapshot", headers=AUTH, params={"content_sha256": digest})
        assert response.status_code == 200
        assert marker not in response.text
        return response.content

    async with client() as api:
        source = await _scenario_asset(api, "bearer-source", 1)
        target = await _scenario_asset(
            api,
            "bearer-target",
            1,
            method="POST",
            path="/orders",
            query=(("order", "fixed"),),
            body_json='{"order":"fixed"}',
            config={"headers": [{"name": "X-Stage", "value": "mock"}]},
        )
        first = {**source, "extract": {"token": "$.data.token"}, "expected_status": 200}
        legacy_draft = {"mode": "serial", "steps": [first, target]}
        legacy = await api.put(legacy_url, headers=AUTH, json=legacy_draft)
        assert legacy.status_code == 200
        legacy_digest = legacy.json()["content_sha256"]
        legacy_snapshot = await read_snapshot(api, legacy_url, legacy_digest)
        bound = {
            **target,
            "variables": {"bearer": "${txn.token}"},
            "synthetic_bearer_parameter": "bearer",
        }
        draft = {"mode": "serial", "steps": [first, bound]}
        saved = await api.put(bound_url, headers=AUTH, json=draft)
        assert saved.status_code == 200
        assert marker not in saved.text
        assert saved.json()["draft"]["steps"][1]["synthetic_bearer_parameter"] == "bearer"
        assert (await api.put(bound_url, headers=AUTH, json=draft)).content == saved.content
        assert (await api.put(bound_url, headers=AUTH, json=legacy_draft)).status_code == 409

        for options in (
            {"synthetic_bearer_parameter": None},
            {"synthetic_bearer_parameter": "unknown"},
            {"variables": {"bearer": "${txn.unknown}"}},
            {"query_bindings": {"bearer": "order"}},
            {"body_bindings": {"bearer": "order"}},
            {"header_bindings": {"bearer": "Cookie"}},
        ):
            invalid = {"mode": "serial", "steps": [first, {**bound, **options}]}
            response = await api.post(SCENARIO_VALIDATION, headers=AUTH, json=invalid)
            assert response.status_code == 422
            assert response.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_INVALID"}}

        for version, config in enumerate(
            (
                {
                    "headers": [
                        {"name": "AuThOrIzAtIoN", "value": {"secret_id": "mock", "version": 1}}
                    ]
                },
                {"headers": [{"name": "Cookie", "value": {"secret_id": "mock", "version": 1}}]},
                {"base_url": "https://other.invalid"},
            ),
            start=2,
        ):
            conflict = await _scenario_asset(api, "bearer-target", version, config=config)
            invalid = {"mode": "serial", "steps": [first, {**bound, **conflict}]}
            response = await api.put(f"{SCENARIO_VERSION}/24", headers=AUTH, json=invalid)
            assert response.status_code == 422
            assert response.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_INVALID"}}
        assert (await api.get(f"{SCENARIO_VERSION}/24", headers=AUTH)).status_code == 404

    async with client() as restarted:
        digest = saved.json()["content_sha256"]
        raw = await read_snapshot(restarted, bound_url, digest)
        assert await read_snapshot(restarted, legacy_url, legacy_digest) == legacy_snapshot

    snapshot = SerialHttpScenarioSnapshot.model_validate_json(raw)
    assert snapshot.model_dump_json().encode() == raw
    response = SerialHttpStepResponse(True, json.dumps({"data": {"token": marker}}).encode(), 200)
    prepared = prepare_next_serial_step(snapshot, (response,))
    assert prepared.parameters == {}
    request = scenarios.prepare_serial_http_request(prepared)
    original = prepare_request(snapshot.payload.steps[1].snapshot, {})
    assert dict(request.headers) == {**dict(original.headers), "authorization": f"Bearer {marker}"}
    assert replace(request, headers=original.headers) == original
    assert all(marker not in repr(value) for value in (response, prepared, request, snapshot))
    assert marker not in caplog.text
    with pytest.raises(PreparationError, match="^SERIAL_SYNTHETIC_BEARER_INVALID$"):
        scenarios.prepare_serial_http_request(prepared, query_bindings={"bearer": "order"})

    old = SerialHttpScenarioSnapshot.model_validate_json(legacy_snapshot)
    assert (
        scenarios.prepare_serial_http_request(prepare_next_serial_step(old, (response,)))
        == original
    )
    assert scenarios.prepare_serial_http_request(prepare_next_serial_step(snapshot, ())) == (
        prepare_request(snapshot.payload.steps[0].snapshot, {})
    )
    assert prepare_next_serial_step(snapshot, (response, SerialHttpStepResponse(True))) is None
    async with client() as restarted:
        assert await read_snapshot(restarted, bound_url, digest) == raw

    # Published drafts already reject these fields. Even a self-consistent internal
    # snapshot carrying them must reject the synthetic binding.
    for update in (
        {"auth": {"kind": "none"}},
        {"auth": {"kind": "bearer", "token": {"secret_id": "mock", "version": 1}}},
        {"signer_ref": {"asset_id": "sign", "version": 1, "content_sha256": "0" * 64}},
        {"approval_id": "test-approval"},
    ):
        modified = json.loads(raw)
        target_snapshot = modified["payload"]["steps"][1]["snapshot"]
        payload = target_snapshot["payload"]
        if "approval_id" in update:
            payload.update(update)
        else:
            payload["config"].update(update)
        target_snapshot["digest"] = checksum(payload)
        modified["digest"] = checksum(modified["payload"])
        with pytest.raises(ValueError, match="SERIAL_SYNTHETIC_BEARER_INVALID"):
            SerialHttpScenarioSnapshot.model_validate(modified)

    def unexpected_render(*args, **kwargs):
        pytest.fail("invalid synthetic response reached request rendering")

    monkeypatch.setattr(scenarios, "prepare_request", unexpected_render)
    for previous, code in (
        (SerialHttpStepResponse(False, response.body, 200), "SERIAL_STEP_FAILED"),
        (SerialHttpStepResponse(True, response.body, 401), "SERIAL_STEP_FAILED"),
        (SerialHttpStepResponse(True, b'{"data":{}}', 200), "SERIAL_VARIABLE_MISSING"),
        (SerialHttpStepResponse(True, b'{"data":{"token":null}}', 200), "SERIAL_VARIABLE_MISSING"),
        *(
            (
                SerialHttpStepResponse(True, json.dumps({"data": {"token": value}}).encode(), 200),
                "SERIAL_SYNTHETIC_BEARER_INVALID",
            )
            for value in (
                True,
                7,
                {},
                [],
                "",
                "arbitrary-mock",
                marker + "\r\nX-Mock: injected",
                marker + "\t",
            )
        ),
    ):
        with pytest.raises(PreparationError, match=f"^{code}$"):
            prepare_next_serial_step(snapshot, (previous,))
    assert marker not in caplog.text
    assert "arbitrary-mock" not in caplog.text


async def test_p05_prepares_fixed_serial_steps_and_stops_on_failure(
    storage, forbid_target_connections, monkeypatch
):
    url = f"{SCENARIO_VERSION}/19"
    credentials = {"token": "${txn.token}"}
    order_variables = {**credentials, "order_id": "${txn.order_id}"}
    token_query = {"token": "token"}
    order_query = {**token_query, "order_id": "order_id"}
    step_specs = (
        ("login", "POST", "/login", {}, {}, {"token": "$.data.token"}, 200, "authenticated"),
        (
            "place-order",
            "POST",
            "/orders",
            credentials,
            token_query,
            {"order_id": "$.data.order_id"},
            201,
            "placed",
        ),
        ("query-order", "GET", "/orders", order_variables, order_query, {}, 200, "open"),
        ("cancel-order", "DELETE", "/orders", order_variables, order_query, {}, 200, "cancelled"),
    )
    async with client() as api:
        steps = []
        references = []
        for request_id, method, path, variables, bindings, extract, status, state in step_specs:
            reference = await _scenario_asset(
                api,
                request_id,
                1,
                method=method,
                path=path,
                query=[(key, "fixed") for key in bindings],
            )
            references.append(reference)
            steps.append(
                {
                    **reference,
                    "variables": variables,
                    "query_bindings": bindings,
                    "extract": extract,
                    "expected_status": status,
                    "body_assertion": {"path": "$.state", "equals": state},
                }
            )
        saved = await api.put(url, headers=AUTH, json={"mode": "serial", "steps": steps})
        assert saved.status_code == 200

    async with client() as restarted:
        result = await restarted.get(
            f"{url}/snapshot",
            headers=AUTH,
            params={"content_sha256": saved.json()["content_sha256"]},
        )
        assert result.status_code == 200

    snapshot = SerialHttpScenarioSnapshot.model_validate_json(result.content)
    original = snapshot.model_dump_json()
    responses = (
        SerialHttpStepResponse(
            True, b'{"state":"authenticated","data":{"token":"synthetic+token"}}', 200
        ),
        SerialHttpStepResponse(
            True, b'{"state":"placed","data":{"order_id":"synthetic/order"}}', 201
        ),
        SerialHttpStepResponse(True, b'{"state":"open"}', 200),
        SerialHttpStepResponse(True, b'{"state":"cancelled"}', 200),
    )
    expected_requests = (
        ("POST", "/login"),
        ("POST", "/orders?token=synthetic%2Btoken"),
        ("GET", "/orders?token=synthetic%2Btoken&order_id=synthetic%2Forder"),
        ("DELETE", "/orders?token=synthetic%2Btoken&order_id=synthetic%2Forder"),
    )
    for index, (method, path) in enumerate(expected_requests):
        prepared = prepare_next_serial_step(snapshot, responses[:index])
        assert prepared is not None
        assert prepared.snapshot.payload.publication.model_dump() == references[index]
        request = scenarios.prepare_serial_http_request(prepared)
        assert (request.method, request.url) == (method, f"https://example.invalid{path}")
    assert prepare_next_serial_step(snapshot, responses) is None

    def unexpected_preparation(*args, **kwargs):
        pytest.fail("failed response prefix reached subsequent step or request preparation")

    monkeypatch.setattr(scenarios, "PreparedSerialHttpStep", unexpected_preparation)
    monkeypatch.setattr(scenarios, "prepare_request", unexpected_preparation)
    for index, failed in enumerate(
        (
            replace(responses[0], succeeded=False),
            replace(responses[1], status_code=200),
            replace(responses[2], body=b'{"state":"closed"}'),
            replace(responses[3], body=b'{"state":"open"}'),
        )
    ):
        invalid = (*responses[:index], failed, *responses[index + 1 :])
        for length in range(index + 1, len(invalid) + 1):
            with pytest.raises(PreparationError, match="^SERIAL_STEP_FAILED$"):
                scenarios.prepare_serial_http_request(
                    prepare_next_serial_step(snapshot, invalid[:length])
                )
    assert snapshot.model_dump_json() == original


async def test_serial_scenario_rejects_invalid_body_assertion(storage, forbid_target_connections):
    url = f"{SCENARIO_VERSION}/18"
    async with client() as api:
        ref = await _scenario_asset(api, "sample", 1)
        for invalid in (
            None,
            [{"path": "$.code", "equals": 1}],
            {"path": "$.items[0].code", "equals": 1},
            {"path": "$.*", "equals": 1},
            {"path": "$.code\n", "equals": 1},
            {"path": "$.code"},
            {"path": "$.code", "equals": None},
            {"path": "$.code", "equals": {"marker": 1}},
            {"path": "$.code", "equals": []},
            {"path": "$.code", "equals": 1, "op": "unsupported-marker"},
        ):
            draft = {"mode": "serial", "steps": [{**ref, "body_assertion": invalid}]}
            for method, path in (("POST", SCENARIO_VALIDATION), ("PUT", url)):
                rejected = await api.request(method, path, headers=AUTH, json=draft)
                assert rejected.status_code == 422
                assert rejected.json() == {"detail": {"code": "HTTP_SCENARIO_DRAFT_INVALID"}}
        assert (await api.get(url, headers=AUTH)).status_code == 404


@pytest.fixture
def serial_admission_operator(storage, monkeypatch):
    operator = "B" * 43
    operator_auth = {"Authorization": f"Bearer {operator}"}
    members = Path(os.environ["PTS_PROJECT_MEMBERS_FILE"])
    members.write_text(
        json.dumps(
            [
                *json.loads(members.read_text()),
                {
                    "member_id": "operator",
                    "token_sha256": hashlib.sha256(operator.encode()).hexdigest(),
                    "project_roles": {"p1": "operator"},
                },
            ]
        )
    )
    monkeypatch.setenv("PTS_PROJECT_MEMBERSHIP_POSTGRES_DSN", storage)
    return operator_auth, PostgresProjectMembership(storage)


async def _save_serial_admission_snapshot(editor, version, steps):
    url = f"{SCENARIO_VERSION}/{version}"
    saved = await editor.put(url, headers=AUTH, json={"mode": "serial", "steps": steps})
    assert saved.status_code == 200
    ref = {"content_sha256": saved.json()["content_sha256"]}
    fixed = await editor.get(f"{url}/snapshot", headers=AUTH, params=ref)
    assert fixed.status_code == 200
    snapshot = fixed.json()
    payload = {"environment": "SIT", **ref, "snapshot_digest": snapshot["digest"]}
    return f"{url}/execution-admission", payload, snapshot


@pytest.mark.parametrize("storage", ["postgres"], indirect=True)
async def test_p05_fixed_serial_execution_admission(
    storage, forbid_target_connections, serial_admission_operator
):
    operator_auth, membership = serial_admission_operator
    async with client() as editor, client() as control:
        source = await _scenario_asset(
            editor, "source", 1, config={"base_url": "https://Source.invalid:8443"}
        )
        target = await _scenario_asset(editor, "target", 1)
        first = {**source, "extract": {"token": "$.token"}}
        synthetic_step = {
            **target,
            "variables": {"bearer": "${txn.token}"},
            "synthetic_bearer_parameter": "bearer",
        }

        admission, payload, snapshot = await _save_serial_admission_snapshot(
            editor, 1, [first, target]
        )
        newer, newer_payload, _ = await _save_serial_admission_snapshot(editor, 2, [first, target])
        synthetic, synthetic_payload, synthetic_snapshot = await _save_serial_admission_snapshot(
            editor, 3, [first, synthetic_step]
        )
        origins = ("https://source.invalid:8443", "https://example.invalid")
        approval = ExecutionApproval(
            project_id="p1",
            environment="SIT",
            plan_sha256=checksum(snapshot),
            target_origins=origins,
        )
        offline_approval = ExecutionApproval(
            project_id="p1",
            environment="SIT",
            plan_sha256=checksum(synthetic_snapshot),
            target_origins=origins,
        )

        membership.replace_execution_approvals("p1", (approval, offline_approval))
        accepted = await control.post(admission, headers=operator_auth, json=payload)
        assert (accepted.status_code, accepted.content) == (204, b"")
        for url, body, status, code in (
            (
                admission,
                {**payload, "snapshot_digest": "a" * 64},
                409,
                "HTTP_SCENARIO_DRAFT_REF_MISMATCH",
            ),
            (
                admission,
                {**payload, "content_sha256": "a" * 64},
                409,
                "HTTP_SCENARIO_DRAFT_REF_MISMATCH",
            ),
            (
                admission.replace("/1/", "/99/"),
                payload,
                404,
                "HTTP_SCENARIO_DRAFT_VERSION_NOT_FOUND",
            ),
            (
                admission.replace("/1/", "/01/"),
                payload,
                422,
                "HTTP_SCENARIO_EXECUTION_ADMISSION_INVALID",
            ),
            (newer, newer_payload, 403, "EXECUTION_NOT_APPROVED"),
            (admission.replace("/p1/", "/p2/"), payload, 403, "PERMISSION_DENIED"),
            (admission, {**payload, "environment": "UAT"}, 403, "EXECUTION_NOT_APPROVED"),
            (
                admission,
                {**payload, "environment": "PRO"},
                422,
                "HTTP_SCENARIO_EXECUTION_ADMISSION_INVALID",
            ),
            (
                admission,
                {**payload, "status": "unknown"},
                422,
                "HTTP_SCENARIO_EXECUTION_ADMISSION_INVALID",
            ),
            (synthetic, synthetic_payload, 403, "HTTP_SCENARIO_SYNTHETIC_BEARER_OFFLINE_ONLY"),
        ):
            denied = await control.post(url, headers=operator_auth, json=body)
            assert (denied.status_code, denied.json()) == (status, {"detail": {"code": code}})

        async def unexpected_body():
            pytest.fail("Editor request body read before project execution authorization")
            yield b""

        denied = await control.post(
            admission,
            headers={**AUTH, "Content-Type": "application/json"},
            content=unexpected_body(),
        )
        assert denied.status_code == 403
        rejected_plan = await control.post(
            f"{PROJECT}/dataset-execution-admission",
            headers=operator_auth,
            json={"environment": "SIT", "plan": synthetic_snapshot},
        )
        assert rejected_plan.status_code == 422

        membership.replace_execution_approvals(
            "p1", (ExecutionApproval(**{**approval.model_dump(), "target_origins": origins[:1]}),)
        )
        missing_origin = await control.post(admission, headers=operator_auth, json=payload)
        assert missing_origin.json() == {"detail": {"code": "EXECUTION_NOT_APPROVED"}}
        assert missing_origin.status_code == 403

        membership.replace_execution_approvals(
            "p2", (ExecutionApproval(**{**approval.model_dump(), "project_id": "p2"}),)
        )
        membership.replace_execution_approvals("p1", ())
        revoked = await control.post(admission, headers=operator_auth, json=payload)
        assert revoked.json() == {"detail": {"code": "EXECUTION_NOT_APPROVED"}}
        assert revoked.status_code == 403

        membership.replace_execution_approvals("p1", (approval,))

        async def revoke_role_after_body_starts():
            membership.change("p1", "test-admin", "operator", "operator", None)
            yield json.dumps(payload).encode()

        revoked_role = await control.post(
            admission,
            headers={**operator_auth, "Content-Type": "application/json"},
            content=revoke_role_after_body_starts(),
        )
        assert revoked_role.status_code == 403
        assert revoked_role.json() == {"detail": {"code": "PERMISSION_DENIED"}}

    items = membership.execution_audit("p1", 0).items
    assert [(item.phase, item.decision) for item in items] == [
        ("admission", "authorized"),
        *[("admission", "execution_not_approved")] * 4,
        ("admission", "permission_denied"),
    ]
    assert items[0].plan_sha256 == approval.plan_sha256
    assert all(item.fencing_token is None for item in items)
    with psycopg.connect(storage) as db:
        for table in ("resource_leases", "outbox_events", "runner_commands"):
            assert db.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
            ).fetchone() == (0,)


@pytest.mark.parametrize("storage", ["postgres"], indirect=True)
async def test_p05_serial_step_denial_stops_before_next_dispatch(
    storage, forbid_target_connections, serial_admission_operator
):
    operator_auth, membership = serial_admission_operator
    async with client() as editor:
        first = await _scenario_asset(
            editor, "first", 1, path="/first", config={"base_url": "https://source.invalid:8443"}
        )
        second = await _scenario_asset(editor, "second", 1, path="/second")
        steps = [{**first, "expected_status": 200}, second]
        _, _, previous = await _save_serial_admission_snapshot(editor, 1, steps)
        admission, payload, current = await _save_serial_admission_snapshot(editor, 2, steps)

    snapshot = SerialHttpScenarioSnapshot.model_validate(current)
    origins = ("https://source.invalid:8443", "https://example.invalid")
    approval = ExecutionApproval(
        project_id="p1", environment="SIT", plan_sha256=checksum(current), target_origins=origins
    )
    old_approval = approval.model_copy(update={"plan_sha256": checksum(previous)})
    membership.replace_execution_approvals("p1", (old_approval, approval))

    sent = []

    def inert_target(request):
        sent.append((request.method, str(request.url)))
        assert sent == [("GET", "https://source.invalid:8443/first")], "unexpected dispatch"
        assert "authorization" not in request.headers
        return httpx.Response(200)

    outcomes = []
    async with (
        client() as control,
        httpx.AsyncClient(transport=httpx.MockTransport(inert_target), trust_env=False) as target,
    ):
        # The test owns dispatch. The real admission route owns each decision.
        for _ in snapshot.payload.steps:
            decision = await control.post(admission, headers=operator_auth, json=payload)
            if decision.status_code != 204:
                break
            step = prepare_next_serial_step(snapshot, tuple(outcomes))
            request = scenarios.prepare_serial_http_request(step)
            response = await target.request(
                request.method, request.url, headers=request.headers, content=request.body
            )
            outcomes.append(
                SerialHttpStepResponse(response.is_success, status_code=response.status_code)
            )
            membership.replace_execution_approvals("p1", (old_approval,))
        reread = await control.get(
            f"{SCENARIO_VERSION}/2/snapshot",
            headers=AUTH,
            params={"content_sha256": payload["content_sha256"]},
        )

    assert outcomes == [SerialHttpStepResponse(True, status_code=200)]
    assert decision.status_code == 403
    assert decision.json() == {"detail": {"code": "EXECUTION_NOT_APPROVED"}}
    assert reread.status_code == 200
    assert reread.json() == current
    assert [
        (item.phase, item.decision, item.plan_sha256, item.fencing_token)
        for item in membership.execution_audit("p1", 0).items
    ] == [
        ("admission", "authorized", approval.plan_sha256, None),
        ("admission", "execution_not_approved", approval.plan_sha256, None),
    ]
    with psycopg.connect(storage) as db:
        for table in ("resource_leases", "outbox_events", "runner_commands"):
            assert db.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
            ).fetchone() == (0,)
