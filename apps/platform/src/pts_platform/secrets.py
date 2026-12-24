"""Private file-backed secrets bound to an approved immutable execution plan."""

import os
import stat
from pathlib import Path

from pydantic import Field, SecretStr, TypeAdapter

from pts_platform.datasets.models import ID, Contract
from pts_platform.execution_authorization import ExecutionEnvironment
from pts_platform.http_spec.models import SecretRef, strict_json, validate_header_value
from pts_platform.http_spec.runtime import runtime_secret_references
from pts_platform.leases.plan import (
    DatasetExecutionPlan,
    PublishedDatasetExecutionPlan,
    SerialDatasetExecutionPlan,
)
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
        return _BoundSecrets(
            self,
            member_id,
            project_id,
            environment,
            plan.authorization(project_id, environment),
            runtime_secret_references(plan.snapshot),
        )

    def bind_serial(
        self,
        member_id: str,
        plan: SerialDatasetExecutionPlan,
        environment: ExecutionEnvironment,
        step_number: int,
    ):
        """The full plan authorizes execution; only the selected step supplies references."""
        if type(step_number) is not int or not 1 <= step_number <= len(plan.snapshot.payload.steps):
            raise SecretAccessDenied
        project_id = plan.snapshot.payload.project_id
        return _BoundSecrets(
            self,
            member_id,
            project_id,
            environment,
            plan.authorization(project_id, environment),
            runtime_secret_references(plan.snapshot.payload.steps[step_number - 1].snapshot),
        )

    def __repr__(self):
        return "ProjectSecretProvider(<private>)"


class _BoundSecrets:
    def __init__(self, provider, member_id, project_id, environment, authorization, refs):
        self._provider = provider
        self._member_id = member_id
        self._project_id = project_id
        self._environment = environment
        self._authorization = authorization
        self._refs = frozenset(refs)

    def __call__(self, request_project: str, ref: SecretRef) -> str:
        return self.resolve_many(request_project, (ref,))[ref]

    def resolve_many(self, request_project: str, refs) -> dict[SecretRef, str]:
        """One current authorization and one protected inventory snapshot per batch, no cache."""
        try:
            refs = tuple(refs)
            if (
                request_project != self._project_id
                or not 1 <= len(refs) <= 64
                or len(set(refs)) != len(refs)
                or not set(refs).issubset(self._refs)
            ):
                raise SecretAccessDenied
            catalog = read_project_members(str(self._provider._members_path))
            member = next(
                (m for m in catalog if m.member_id == self._member_id and m.active()), None
            )
            if (
                member is None
                or self._provider._membership.record_execution_decision(
                    self._project_id,
                    self._member_id,
                    member.project_roles.get(self._project_id),
                    self._authorization,
                )
                != "authorized"
            ):
                raise SecretAccessDenied
            entries = self._provider._entries()
            return {
                ref: entries[(self._project_id, self._environment, ref)].get_secret_value()
                for ref in refs
            }
        except Exception:
            raise SecretAccessDenied from None

    def __repr__(self):
        return "BoundSecrets(<private>)"
