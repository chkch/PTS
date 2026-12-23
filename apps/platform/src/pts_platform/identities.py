"""Operator-owned local identities; tokens are only returned at issuance."""

import fcntl
import hashlib
import json
import os
import secrets
import tempfile
from contextlib import contextmanager
from pathlib import Path

from pts_platform.project_membership import ProjectMember, read_project_members


@contextmanager
def locked_catalog(path: Path):
    """Serialize local writers and atomically publish a complete catalog to readers."""
    with path.with_name(path.name + ".lock").open("a") as lock:
        os.chmod(lock.name, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def write_catalog(path: Path, members: tuple[ProjectMember, ...]) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=".pts-members-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump([member.model_dump(mode="json") for member in members], output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def manage_identity(path: Path, action: str, member_id: str | None, *, roles=None, expires=None):
    with locked_catalog(path):
        members = read_project_members(str(path)) if path.exists() else ()
        if action == "list":
            return {
                "items": [
                    {
                        "member_id": member.member_id,
                        "enabled": member.enabled,
                        "active": member.active(),
                        "expires_at": member.expires_at.isoformat() if member.expires_at else None,
                        "project_roles": member.project_roles,
                    }
                    for member in members
                ]
            }
        by_id = {member.member_id: member for member in members}
        if (action == "create") == (member_id in by_id):
            raise ValueError("IDENTITY_CONFLICT")
        token = secrets.token_urlsafe(32) if action in ("create", "rotate") else None
        if action == "create":
            member = ProjectMember(
                member_id=member_id,
                token_sha256=hashlib.sha256(token.encode()).hexdigest(),
                project_roles=roles or {},
                expires_at=expires,
            )
        else:
            previous = by_id[member_id]
            changes = {}
            if token:
                changes["token_sha256"] = hashlib.sha256(token.encode()).hexdigest()
            elif action in ("enable", "disable"):
                changes["enabled"] = action == "enable"
            else:
                raise ValueError("IDENTITY_ACTION_INVALID")
            member = ProjectMember.model_validate(previous.model_dump() | changes)
        by_id[member_id] = member
        write_catalog(path, tuple(by_id.values()))
        return {"member_id": member.member_id, "enabled": member.enabled} | (
            {"token": token} if token else {}
        )
