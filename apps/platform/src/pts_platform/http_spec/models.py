"""Immutable HTTP contracts. Registry and approvals are server-owned inputs."""

import hashlib
import json
import re
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

ID = Annotated[StrictStr, Field(min_length=1, max_length=128, pattern=r"^\S+$")]
Digest = Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{64}$")]
Positive = Annotated[StrictInt, Field(gt=0)]
ExpectedHttpStatus = Annotated[StrictInt, Field(ge=100, le=599)]
Scope = Literal["platform", "project", "environment", "scenario", "chain", "api", "execution"]
SCOPES = ("platform", "project", "environment", "scenario", "chain", "api", "execution")
SENSITIVE_HEADERS = {"authorization", "proxy-authorization", "cookie", "x-api-key"}


def _reject_null_status(value: object) -> object:
    if value is None:
        raise ValueError("expected_status must be an integer")
    return value


OptionalExpectedHttpStatus = Annotated[
    ExpectedHttpStatus | None,
    BeforeValidator(_reject_null_status, json_schema_input_type=ExpectedHttpStatus),
]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


def canonical(value) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def checksum(value) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def strict_json(text: str):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError("non-finite JSON number")

    value = json.loads(text, object_pairs_hook=pairs, parse_constant=reject_constant)
    canonical(value)  # Also catches overflow from e.g. 1e999.
    return value


def validate_header_value(value: str) -> str:
    if any(ord(c) < 32 and c != "\t" or ord(c) == 127 for c in value):
        raise ValueError("invalid HTTP header value")
    return value


class SecretRef(Contract):
    secret_id: ID
    version: Positive


class ProfileRef(Contract):
    asset_id: ID
    version: Positive
    content_sha256: Digest


class Header(Contract):
    name: Annotated[StrictStr, Field(pattern=r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")]
    value: StrictStr | SecretRef | None
    sensitive: StrictBool = False

    @field_validator("name")
    @classmethod
    def lowercase(cls, value):
        return value.lower()

    @model_validator(mode="after")
    def protect_values(self) -> Self:
        if isinstance(self.value, str):
            validate_header_value(self.value)
            if self.sensitive or self.name in SENSITIVE_HEADERS:
                raise ValueError("sensitive headers require SecretRef")
        return self


class NoAuth(Contract):
    kind: Literal["none"] = "none"


class BearerAuth(Contract):
    kind: Literal["bearer"] = "bearer"
    token: SecretRef


Auth = Annotated[NoAuth | BearerAuth, Field(discriminator="kind")]


class HttpConfig(Contract):
    base_url: StrictStr | None = None
    headers: tuple[Header, ...] = ()
    auth: Auth | None = None
    connect_timeout_ms: Positive | None = None
    request_timeout_ms: Positive | None = None
    tls_verify: StrictBool | None = None
    follow_redirects: StrictBool | None = None
    retries: Annotated[StrictInt, Field(ge=0)] | None = None
    signer_ref: ProfileRef | None = None

    @field_validator("base_url")
    @classmethod
    def valid_base_url(cls, value):
        if value is None:
            return value
        try:
            parsed = urlsplit(value)
            port = parsed.port
        except ValueError as error:
            raise ValueError("invalid base URL") from error
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or any(c in value for c in "?#{}")
            or "%" in parsed.hostname
            or re.search(r"%(?![0-9A-Fa-f]{2})", value)
            or (port is not None and not 0 < port <= 65535)
            or any(c.isspace() or ord(c) < 32 for c in value)
            or "\\" in value
        ):
            raise ValueError("base URL requires HTTP(S), no credentials/query/fragment")
        return value.rstrip("/")

    @model_validator(mode="after")
    def unique_headers(self) -> Self:
        names = [h.name for h in self.headers]
        if len(names) != len(set(names)):
            raise ValueError("duplicate case-insensitive header")
        return self


class ProfileVersion(Contract):
    project_id: ID
    ref: ProfileRef
    status: Literal["draft", "published"]
    config: HttpConfig


class Layer(Contract):
    scope: Scope
    profiles: tuple[ProfileRef, ...] = ()
    config: HttpConfig = HttpConfig()


class ApprovedOverride(Contract):
    approval_id: ID
    project_id: ID
    override_sha256: Digest


class QueryParam(Contract):
    name: Annotated[StrictStr, Field(min_length=1)]
    value: StrictStr


class HttpRequestSpec(Contract):
    project_id: ID
    request_id: ID
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"] = "GET"
    path: StrictStr
    query: tuple[QueryParam, ...] = ()
    body_json: StrictStr | None = None

    @field_validator("path")
    @classmethod
    def valid_path(cls, value):
        if (
            not value.startswith("/")
            or value.startswith("//")
            or any(c in value for c in "?#\\")
            or any(ord(c) < 32 for c in value)
        ):
            raise ValueError("path must be an absolute HTTP path without query/fragment")
        return value

    @field_validator("body_json")
    @classmethod
    def canonical_body(cls, value):
        return canonical(strict_json(value)) if value is not None else None


class Source(Contract):
    field: StrictStr
    scope: Scope
    profile: ProfileRef | None = None


class ResolvedHttpRequest(Contract):
    spec: HttpRequestSpec
    config: HttpConfig
    sources: tuple[Source, ...]
    profile_versions: tuple[ProfileRef, ...]
    approval_id: ID | None = None

    @model_validator(mode="after")
    def fully_resolved(self) -> Self:
        required = (
            "base_url",
            "connect_timeout_ms",
            "request_timeout_ms",
            "tls_verify",
            "follow_redirects",
            "retries",
        )
        if any(getattr(self.config, key) is None for key in required) or any(
            header.value is None for header in self.config.headers
        ):
            raise ValueError("resolved configuration required")
        return self


class Snapshot(Contract):
    schema_version: Literal[1] = 1
    payload: ResolvedHttpRequest
    digest: Digest

    @model_validator(mode="after")
    def verify_digest(self) -> Self:
        if self.digest != checksum(self.payload.model_dump(mode="json")):
            raise ValueError("snapshot digest mismatch")
        return self
