"""Contracts for project-scoped execution approval of an immutable plan."""

import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, StrictStr, field_validator

from pts_platform.datasets.models import ID, Contract, Digest

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_ORIGIN = re.compile(rf"(https?)://((?:{_LABEL}\.)+{_LABEL})(?::([1-9][0-9]{{0,4}}))?", re.ASCII)
ExecutionEnvironment = Literal["DEV", "SIT", "UAT", "PRE"]


def target_origin(url: str) -> str:
    """Derive the B01 origin from a validated HTTP base URL without resolving it."""
    target = urlsplit(url)
    default_port = 443 if target.scheme == "https" else 80
    origin = f"{target.scheme}://{target.hostname}"
    if target.port is not None and target.port != default_port:
        origin = f"{origin}:{target.port}"
    return origin


class ExecutionAuthorization(Contract):
    environment: ExecutionEnvironment
    plan_sha256: Digest
    target_origins: Annotated[tuple[StrictStr, ...], Field(min_length=1, max_length=32)]

    @field_validator("target_origins")
    @classmethod
    def canonical_origins(cls, origins: tuple[str, ...]) -> tuple[str, ...]:
        for origin in origins:
            match = _ORIGIN.fullmatch(origin)
            if match is None:
                raise ValueError("expected a canonical HTTP origin")
            scheme, host, port = match.groups()
            default_port = 443 if scheme == "https" else 80
            if (
                len(host) > 253
                or not host.rsplit(".", 1)[1][0].isalpha()
                or (port is not None and (int(port) > 65535 or int(port) == default_port))
            ):
                raise ValueError("expected a canonical HTTP origin")
        if len(set(origins)) != len(origins):
            raise ValueError("duplicate target origin")
        return tuple(sorted(origins))


class ExecutionApproval(ExecutionAuthorization):
    project_id: ID
