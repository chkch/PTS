"""Private file-backed secrets bound to an approved immutable execution plan."""

import os
import stat
from pathlib import Path

from pydantic import Field, SecretStr, TypeAdapter

from pts_platform.datasets.models import ID, Contract
from pts_platform.execution_authorization import ExecutionEnvironment
from pts_platform.http_spec.models import SecretRef, strict_json, validate_header_value
from pts_platform.leases.plan import DatasetExecutionPlan, PublishedDatasetExecutionPlan
from pts_platform.project_membership import PostgresProjectMembership, read_project_members


class SecretAccessDenied(ValueError):
    def __init__(self):
        super().__init__("SECRET_ACCESS_DENIED")


class SecretEntry(Contract):
    project_id: ID
    environment: ExecutionEnvironment
    ref: SecretRef
    value: SecretStr = Field(repr=False)


class ProjectSecretProvider:
    def __init__(self, path: Path, members_path: Path, membership: PostgresProjectMembership):
        self._path = path
        self._members_path = members_path
        self._membership = membership
        self._entries()  # Reject ambiguous/unprotected configuration before serving.

    def _entries(self) -> dict:
        descriptor = None
        try:
            descriptor = os.open(self._path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o077
            ):
                raise ValueError
            with os.fdopen(descriptor, "rb") as source:
                descriptor = None
                raw = source.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise ValueError
            entries = TypeAdapter(tuple[SecretEntry, ...]).validate_python(
                strict_json(raw.decode("utf-8"))
            )
            result = {}
            for entry in entries:
                key = (entry.project_id, entry.environment, entry.ref)
                value = entry.value.get_secret_value()
                if key in result or not value or len(value.encode()) > 8192:
                    raise ValueError
                validate_header_value(value)
                result[key] = entry.value
            return result
        except Exception:
            raise SecretAccessDenied from None
        finally:
            if descriptor is not None:
                os.close(descriptor)

    def bind(
        self,
        member_id: str,
        plan: DatasetExecutionPlan | PublishedDatasetExecutionPlan,
        environment: ExecutionEnvironment,
    ):
        """Trusted execution code supplies the complete frozen plan, never an HTTP caller."""
        project_id = plan.snapshot.payload.spec.project_id
        authorization = plan.authorization(project_id, environment)
        config = plan.snapshot.payload.config
        refs = {header.value for header in config.headers if isinstance(header.value, SecretRef)}
        if config.auth is not None and config.auth.kind == "bearer":
            refs.add(config.auth.token)

        def resolve(request_project: str, ref: SecretRef) -> str:
            try:
                if request_project != project_id or ref not in refs:
                    raise SecretAccessDenied
                catalog = read_project_members(str(self._members_path))
                member = next((m for m in catalog if m.member_id == member_id and m.active()), None)
                if (
                    member is None
                    or self._membership.record_execution_decision(
                        project_id, member_id, member.project_roles.get(project_id), authorization
                    )
                    != "authorized"
                ):
                    raise SecretAccessDenied
                value = self._entries()[(project_id, environment, ref)]
                return value.get_secret_value()
            except Exception:
                raise SecretAccessDenied from None

        return resolve

    def __repr__(self):
        return "ProjectSecretProvider(<private>)"
