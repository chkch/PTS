"""Live catalog changes revoke both API access and formal execution identity grants."""

import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient
from pts_platform.cli import main
from pts_platform.control_plane import app_from_environment
from pts_platform.identities import manage_identity
from pts_platform.project_membership import execution_member_roles


@pytest.fixture
def deployment(tmp_path):
    path = tmp_path / "members.json"
    issued = manage_identity(path, "create", "alice", roles={"p1": "editor"})
    env = {"PTS_PROJECT_MEMBERS_FILE": str(path), "PTS_DATASET_DB": str(tmp_path / "data.db")}
    return path, issued["token"], TestClient(app_from_environment(env))


def test_issue_login_rotate_and_disable_without_restart(deployment):
    path, old_token, client = deployment

    def login(token):
        return client.get("/api/v1/session", headers={"Authorization": "Bearer " + token})

    assert login(old_token).json() == {"kind": "member", "member_id": "alice"}
    assert login(old_token).headers["cache-control"] == "no-store"
    assert old_token not in path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    new_token = manage_identity(path, "rotate", "alice")["token"]
    assert login(old_token).status_code == 401
    assert login(new_token).status_code == 200
    manage_identity(path, "disable", "alice")
    assert login(new_token).status_code == 401
    assert execution_member_roles(str(path)) == {}
    manage_identity(path, "enable", "alice")
    assert login(new_token).status_code == 200


def test_live_project_role_change_and_new_identity(deployment):
    path, token, client = deployment
    headers = {"Authorization": "Bearer " + token}
    url = "/api/v1/projects/p1/http-request-drafts"
    body = {"request_id": "r", "source": "https://example.test"}
    assert client.post(url, headers=headers, json=body).status_code == 200
    catalog = json.loads(path.read_text())
    catalog[0]["project_roles"] = {"p2": "editor"}
    path.write_text(json.dumps(catalog))
    assert client.post(url, headers=headers, json=body).status_code == 403
    bob = manage_identity(path, "create", "bob", roles={"p1": "editor"})
    assert (
        client.post(url, headers={"Authorization": "Bearer " + bob["token"]}, json=body).status_code
        == 200
    )


def test_expired_identity_denied_in_api_and_formal_catalog(deployment):
    path, _, client = deployment
    expired = manage_identity(
        path,
        "create",
        "expired",
        roles={"p1": "operator"},
        expires=datetime.now(UTC) - timedelta(seconds=1),
    )
    assert (
        client.get(
            "/api/v1/session", headers={"Authorization": "Bearer " + expired["token"]}
        ).status_code
        == 401
    )
    assert "expired" not in execution_member_roles(str(path))


@pytest.mark.parametrize("damage", ["missing", "duplicate-id", "duplicate-token", "malformed"])
def test_catalog_damage_fails_closed_without_echo(deployment, damage):
    path, token, client = deployment
    catalog = json.loads(path.read_text())
    if damage == "missing":
        path.unlink()
    elif damage == "malformed":
        path.write_text("private-invalid-catalog")
    else:
        second = dict(catalog[0])
        if damage == "duplicate-id":
            second["token_sha256"] = sha256(b"other").hexdigest()
        else:
            second["member_id"] = "other"
        path.write_text(json.dumps(catalog + [second]))
    response = client.get("/api/v1/session", headers={"Authorization": "Bearer " + token})
    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "IDENTITY_CATALOG_UNAVAILABLE"}}
    assert token not in response.text


def test_cli_issues_once_and_never_lists_hashes(tmp_path, capsys):
    path = tmp_path / "members.json"
    assert (
        main(
            [
                "identity",
                "create",
                "alice",
                "--file",
                str(path),
                "--project",
                "p1",
                "--role",
                "operator",
            ]
        )
        == 0
    )
    token = json.loads(capsys.readouterr().out)["token"]
    assert len(token) == 43
    assert main(["identity", "list", "--file", str(path)]) == 0
    result = capsys.readouterr().out
    assert token not in result and "token_sha256" not in result
    assert main(["identity", "create", "alice", "--file", str(path)]) == 2
    assert "IDENTITY_CONFIGURATION_INVALID" in capsys.readouterr().out
    manage_identity(path, "disable", "alice")
    assert main(["identity", "rotate", "alice", "--file", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["enabled"] is False


def test_identity_cli_does_not_need_databases(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("PTS_POSTGRES_DSN", raising=False)
    monkeypatch.delenv("PTS_CLICKHOUSE_DSN", raising=False)
    path = tmp_path / "members.json"
    assert (
        main(["identity", "create", "alice", "--file", str(path), "--expires-at", "2030-01-01"])
        == 2
    )
    assert not path.exists()
    capsys.readouterr()


def test_live_catalog_cannot_enable_admin_without_postgres_membership(deployment):
    path, token, client = deployment
    catalog = json.loads(path.read_text())
    catalog[0]["project_roles"] = {"p1": "admin"}
    path.write_text(json.dumps(catalog))
    response = client.get("/api/v1/session", headers={"Authorization": "Bearer " + token})
    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "IDENTITY_CATALOG_UNAVAILABLE"}}
