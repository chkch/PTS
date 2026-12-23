"""Private secret inventory protection; parsing never echoes values."""

import json

import pytest
from pts_platform.project_membership import PostgresProjectMembership
from pts_platform.secrets import ProjectSecretProvider, SecretAccessDenied, SecretEntry


@pytest.mark.parametrize(
    "damage",
    [
        "permissions",
        "symlink",
        "directory",
        "duplicate",
        "newline",
        "empty",
        "PRO",
        "oversized",
        "invalid",
        "duplicate-key",
    ],
)
def test_secret_inventory_invalid_or_unprotected_files_are_rejected(tmp_path, damage):
    path = tmp_path / "secrets.json"
    entry = {
        "project_id": "p1",
        "environment": "SIT",
        "ref": {"secret_id": "token", "version": 1},
        "value": "private-marker",
    }
    path.write_text(json.dumps([entry]))
    path.chmod(0o600)
    if damage == "permissions":
        path.chmod(0o644)
    elif damage == "symlink":
        link = tmp_path / "link.json"
        link.symlink_to(path)
        path = link
    elif damage == "directory":
        path = tmp_path
    elif damage == "duplicate":
        path.write_text(json.dumps([entry, entry]))
    elif damage == "newline":
        path.write_text(json.dumps([{**entry, "value": "private-marker\r\ninjected"}]))
    elif damage == "empty":
        path.write_text(json.dumps([{**entry, "value": ""}]))
    elif damage == "PRO":
        path.write_text(json.dumps([{**entry, "environment": "PRO"}]))
    elif damage == "oversized":
        path.write_text(" " * (1024 * 1024 + 1))
    elif damage == "invalid":
        path.write_text("private-marker")
    else:
        path.write_text('[{"value":"private-marker","value":"other"}]')
    with pytest.raises(SecretAccessDenied) as error:
        ProjectSecretProvider(path, tmp_path / "members.json", PostgresProjectMembership(""))
    assert str(error.value) == "SECRET_ACCESS_DENIED"


def test_secret_entry_hides_values_in_repr_and_serialization():
    entry = SecretEntry(
        project_id="p",
        environment="SIT",
        ref={"secret_id": "token", "version": 1},
        value="private-marker",
    )
    assert "private-marker" not in repr(entry) + entry.model_dump_json()
