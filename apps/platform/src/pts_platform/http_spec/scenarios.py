"""Serial HTTP scenario drafts, immutable snapshots, and offline preparation."""

import hashlib
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Annotated, Literal, Self

import psycopg
from pydantic import (
    Field,
    JsonValue,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from pts_platform.execution_authorization import (
    ExecutionAuthorization,
    ExecutionEnvironment,
    target_origin,
)
from pts_platform.version_storage import VersionKey, VersionRow, VersionRows

from .assets import (
    HTTP_ASSET_VERSION,
    HttpDraftVersionStore,
    HttpPublishedVersion,
    PublishedHttpRequest,
    PublishedSnapshot,
)
from .models import (
    ID,
    Contract,
    Digest,
    OptionalExpectedHttpStatus,
    Positive,
    SecretRef,
    canonical,
    checksum,
    strict_json,
)
from .runtime import (
    PreparationError,
    RuntimeRequest,
    SecretResolver,
    check_body_binding_target,
    check_query_binding_targets,
    prepare_request,
)


class HttpScenarioDraftVersionError(ValueError):
    """Input-independent errors from scenario validation and version storage."""


_VARIABLE_NAME = r"[A-Za-z_][A-Za-z_0-9]*"
VariableName = Annotated[StrictStr, Field(pattern=rf"^{_VARIABLE_NAME}$")]
DataColumnName = Annotated[StrictStr, Field(max_length=128, pattern=rf"^{_VARIABLE_NAME}$")]
ExtractSelector = Annotated[StrictStr, Field(pattern=r"\S")]
TransactionReference = Annotated[StrictStr, Field(pattern=rf"^\$\{{txn\.{_VARIABLE_NAME}\}}$")]
_TXN_PREFIX = "${txn."
_OBJECT_SELECTOR = re.compile(rf"\$\.(?:{_VARIABLE_NAME}\.)*{_VARIABLE_NAME}")
_SYNTHETIC_BEARER = "p05-offline-fixture-only"
_RUNTIME_BEARER = re.compile(r"[A-Za-z0-9._~+/\-]+=*")


def serial_bearer_value(value: object) -> str:
    if type(value) is not str or len(value) > 8192 or _RUNTIME_BEARER.fullmatch(value) is None:
        raise PreparationError("SERIAL_BEARER_INVALID")
    return value


def _check_runtime_bearer_target(payload: PublishedHttpRequest) -> None:
    config = payload.config
    if (
        config.auth is not None
        or config.signer_ref is not None
        or any(header.name == "authorization" for header in config.headers)
    ):
        raise PreparationError("SERIAL_BEARER_CONFLICT")


def _check_synthetic_bearer_target(payload: PublishedHttpRequest) -> None:
    config = payload.config
    if (
        config.base_url != "https://example.invalid"
        or config.auth is not None
        or config.signer_ref is not None
        or payload.approval_id is not None
        or any(
            header.name == "authorization" or isinstance(header.value, SecretRef)
            for header in config.headers
        )
    ):
        raise PreparationError("SERIAL_SYNTHETIC_BEARER_INVALID")


class SerialHttpBodyAssertion(Contract):
    path: StrictStr
    equals: (
        StrictStr | StrictBool | StrictInt | Annotated[StrictFloat, Field(allow_inf_nan=False)]
    ) = Field(repr=False)

    @field_validator("path")
    @classmethod
    def check_path(cls, path: str) -> str:
        if _OBJECT_SELECTOR.fullmatch(path) is None:
            raise ValueError("body assertion requires a fixed JSON object path")
        return path

    @field_validator("equals")
    @classmethod
    def check_text(cls, value: str | bool | int | float) -> str | bool | int | float:
        if isinstance(value, str):
            value.encode("utf-8")
        return value


def _check_bindings(
    query_bindings: Mapping[str, str],
    body_bindings: Mapping[str, str],
    parameters: Mapping[str, object],
) -> None:
    if body_bindings and (
        len(body_bindings) != 1
        or query_bindings.keys() & body_bindings.keys()
        or (query_bindings.keys() | body_bindings.keys()) != parameters.keys()
        or any(not isinstance(name, str) for name in body_bindings.values())
    ):
        raise PreparationError("SERIAL_BODY_BINDING_INVALID")
    if (
        (not body_bindings and query_bindings.keys() != parameters.keys())
        or any(not isinstance(name, str) for name in query_bindings.values())
        or len(set(query_bindings.values())) != len(query_bindings)
    ):
        raise PreparationError("SERIAL_QUERY_BINDINGS_INVALID")


class SerialHttpScenarioStepOptions(Contract):
    extract: dict[VariableName, ExtractSelector] = Field(
        default_factory=dict, exclude_if=lambda v: not v
    )
    variables: dict[VariableName, TransactionReference] = Field(
        default_factory=dict, exclude_if=lambda v: not v
    )
    data_variables: dict[VariableName, DataColumnName] = Field(
        default_factory=dict, exclude_if=lambda v: not v
    )
    query_bindings: dict[VariableName, StrictStr] = Field(
        default_factory=dict, exclude_if=lambda v: not v
    )

    body_bindings: dict[VariableName, StrictStr] = Field(
        default_factory=dict, max_length=1, exclude_if=lambda v: not v
    )
    synthetic_bearer_parameter: VariableName | None = Field(
        default=None, validate_default=False, exclude_if=lambda parameter: parameter is None
    )
    runtime_bearer_parameter: VariableName | None = Field(
        default=None, validate_default=False, exclude_if=lambda parameter: parameter is None
    )

    expected_status: OptionalExpectedHttpStatus = Field(
        default=None, validate_default=False, exclude_if=lambda status: status is None
    )
    body_assertion: SerialHttpBodyAssertion | None = Field(
        default=None, validate_default=False, exclude_if=lambda assertion: assertion is None
    )

    @field_validator(
        "body_assertion", mode="before", json_schema_input_type=SerialHttpBodyAssertion
    )
    @classmethod
    def check_body_assertion(cls, assertion: object) -> object:
        if assertion is None:
            raise ValueError("body assertion must be an object")
        return assertion

    @field_validator(
        "synthetic_bearer_parameter", mode="before", json_schema_input_type=VariableName
    )
    @classmethod
    def check_synthetic_bearer_parameter(cls, parameter: object) -> object:
        if parameter is None:
            raise ValueError("synthetic bearer parameter must be a variable name")
        return parameter

    @field_validator("runtime_bearer_parameter", mode="before", json_schema_input_type=VariableName)
    @classmethod
    def check_runtime_bearer_parameter(cls, parameter: object) -> object:
        if parameter is None:
            raise ValueError("runtime bearer parameter must be a variable name")
        return parameter

    @model_validator(mode="after")
    def check_bindings(self) -> Self:
        if self.variables.keys() & self.data_variables.keys():
            raise PreparationError("SERIAL_DATA_BINDINGS_INVALID")
        if self.runtime_bearer_parameter is not None:
            parameters = self.variables | self.data_variables
            if (
                self.synthetic_bearer_parameter is not None
                or self.runtime_bearer_parameter not in parameters
            ):
                raise PreparationError("SERIAL_BEARER_INVALID")
            del parameters[self.runtime_bearer_parameter]
            _check_bindings(self.query_bindings, self.body_bindings, parameters)
        elif self.synthetic_bearer_parameter is not None:
            if (
                self.variables.keys() != {self.synthetic_bearer_parameter}
                or self.data_variables
                or self.query_bindings
                or self.body_bindings
            ):
                raise PreparationError("SERIAL_SYNTHETIC_BEARER_INVALID")
        elif self.query_bindings or self.body_bindings or self.data_variables:
            _check_bindings(
                self.query_bindings, self.body_bindings, self.variables | self.data_variables
            )
        return self

    def check_binding_targets(self, payload: PublishedHttpRequest) -> None:
        spec = payload.spec
        if self.synthetic_bearer_parameter is not None:
            _check_synthetic_bearer_target(payload)
        if self.runtime_bearer_parameter is not None:
            _check_runtime_bearer_target(payload)
        if self.query_bindings:
            check_query_binding_targets(spec, self.query_bindings.values())
        if self.body_bindings:
            body = strict_json(spec.body_json) if spec.body_json is not None else None
            check_body_binding_target(body, next(iter(self.body_bindings.values())))


def _transaction_name(reference: str) -> str:
    return reference[len(_TXN_PREFIX) : -1]


def _check_variable_order(steps: tuple[SerialHttpScenarioStepOptions, ...]) -> None:
    declared: set[str] = set()
    for step in steps:
        for reference in step.variables.values():
            if _transaction_name(reference) not in declared:
                raise ValueError("transaction variable must be declared by an earlier step")
        declared.update(step.extract)


class SerialHttpScenarioStep(HttpPublishedVersion, SerialHttpScenarioStepOptions):
    on_failure: Literal["stop_transaction"] = "stop_transaction"


class SerialHttpScenarioDraft(Contract):
    mode: Literal["serial"]
    steps: Annotated[tuple[SerialHttpScenarioStep, ...], Field(min_length=1, max_length=100)]

    @model_validator(mode="after")
    def check_variable_order(self) -> Self:
        _check_variable_order(self.steps)
        return self

    def check_project(self, project_id: str) -> None:
        if "\x00" in project_id or any(
            step.project_id != project_id
            or "\x00" in step.request_id
            or not HTTP_ASSET_VERSION.fullmatch(str(step.version))
            for step in self.steps
        ):
            raise HttpScenarioDraftVersionError("HTTP_SCENARIO_DRAFT_INVALID")


class HttpScenarioDraftVersion(Contract):
    project_id: ID
    scenario_id: ID
    version: Positive
    status: Literal["draft"] = "draft"
    content_sha256: Digest
    draft: SerialHttpScenarioDraft


class SerialHttpScenarioSnapshotStep(SerialHttpScenarioStepOptions):
    on_failure: Literal["stop_transaction"]
    snapshot: PublishedSnapshot


class SerialHttpScenarioSnapshotPayload(Contract):
    project_id: ID
    scenario_id: ID
    version: Positive
    content_sha256: Digest
    mode: Literal["serial"]
    steps: Annotated[
        tuple[SerialHttpScenarioSnapshotStep, ...], Field(min_length=1, max_length=100)
    ]

    @model_validator(mode="after")
    def check_steps(self) -> Self:
        if any(
            step.snapshot.payload.publication.project_id != self.project_id for step in self.steps
        ):
            raise ValueError("step publication must match the scenario project")
        _check_variable_order(self.steps)
        for step in self.steps:
            step.check_binding_targets(step.snapshot.payload)
        return self


class SerialHttpScenarioSnapshot(Contract):
    schema_version: Literal[1] = 1
    payload: SerialHttpScenarioSnapshotPayload
    digest: Digest

    @model_validator(mode="after")
    def verify_digest(self) -> Self:
        if self.digest != checksum(self.payload.model_dump(mode="json")):
            raise ValueError("scenario snapshot digest mismatch")
        return self


def serial_execution_authorization(
    snapshot: SerialHttpScenarioSnapshot, environment: ExecutionEnvironment
) -> ExecutionAuthorization:
    """Bind a read-only admission decision to a server-resolved serial snapshot."""
    origins = set()
    for step in snapshot.payload.steps:
        if step.synthetic_bearer_parameter is not None:
            raise HttpScenarioDraftVersionError("HTTP_SCENARIO_SYNTHETIC_BEARER_OFFLINE_ONLY")
        url = step.snapshot.payload.config.base_url
        if url is None:
            raise ValueError("serial step requires a base URL")
        origins.add(target_origin(url))
    return ExecutionAuthorization(
        environment=environment,
        plan_sha256=checksum(snapshot.model_dump(mode="json")),
        target_origins=tuple(origins),
    )


@dataclass(frozen=True)
class SerialHttpStepResponse:
    """Caller-supplied outcome, synthetic body, and HTTP status for a completed step."""

    succeeded: bool
    body: bytes | None = field(default=None, repr=False)
    status_code: int | None = None


@dataclass(frozen=True)
class PreparedSerialHttpStep:
    snapshot: PublishedSnapshot
    parameters: dict[str, JsonValue] = field(repr=False)
    query_bindings: Mapping[str, str] = field(default_factory=dict)
    body_bindings: Mapping[str, str] = field(default_factory=dict)
    synthetic_bearer: bool = False
    runtime_bearer_parameter: str | None = None


def prepare_serial_http_request(
    step: PreparedSerialHttpStep,
    *,
    query_bindings: Mapping[str, str] | None = None,
    secret_resolver: SecretResolver | None = None,
) -> RuntimeRequest:
    """Map synthetic step parameters to fixed request fields for offline preparation."""
    if step.synthetic_bearer:
        if (
            step.parameters
            or step.query_bindings
            or step.body_bindings
            or query_bindings
            or step.runtime_bearer_parameter is not None
        ):
            raise PreparationError("SERIAL_SYNTHETIC_BEARER_INVALID")
        _check_synthetic_bearer_target(step.snapshot.payload)
        request = prepare_request(step.snapshot, {})
        headers = tuple(
            sorted((*request.headers, ("authorization", f"Bearer {_SYNTHETIC_BEARER}")))
        )
        return replace(request, headers=headers)
    if (
        (step.query_bindings or step.body_bindings)
        and query_bindings is not None
        and query_bindings != step.query_bindings
    ):
        raise PreparationError("SERIAL_QUERY_BINDINGS_INVALID")
    parameters = step.parameters.copy()
    bearer = None
    if step.runtime_bearer_parameter is not None:
        _check_runtime_bearer_target(step.snapshot.payload)
        try:
            bearer = serial_bearer_value(parameters.pop(step.runtime_bearer_parameter))
        except KeyError:
            raise PreparationError("SERIAL_VARIABLE_MISSING") from None
    bindings = step.query_bindings or query_bindings or {}
    _check_bindings(bindings, step.body_bindings, parameters)
    query_values = {name: parameters[parameter] for parameter, name in bindings.items()}
    if not step.body_bindings:
        request = prepare_request(
            step.snapshot, {}, query_values=query_values, secret_resolver=secret_resolver
        )
    else:
        parameter, name = next(iter(step.body_bindings.items()))
        request = prepare_request(
            step.snapshot,
            {},
            query_values=query_values,
            body_binding=(name, parameters[parameter]),
            secret_resolver=secret_resolver,
        )
    if bearer is not None:
        request = replace(
            request,
            headers=tuple(sorted((*request.headers, ("authorization", "Bearer " + bearer)))),
        )
    return request


def _object_path_value(value: JsonValue, selector: str) -> JsonValue:
    for key in selector[2:].split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _extract_value(value: JsonValue, selector: str) -> JsonValue:
    if _OBJECT_SELECTOR.fullmatch(selector) is None:
        raise PreparationError("SERIAL_EXTRACT_SELECTOR_UNSUPPORTED")
    value = _object_path_value(value, selector)
    if value is None:
        raise PreparationError("SERIAL_VARIABLE_MISSING")
    return value


def serial_response_variables(
    step: SerialHttpScenarioSnapshotStep, response: SerialHttpStepResponse
) -> dict[str, JsonValue]:
    """Validate assertions before extracting values; never retain the response."""
    extracted: dict[str, JsonValue] = {}
    if not response.succeeded or (
        step.expected_status is not None
        and (type(response.status_code) is not int or response.status_code != step.expected_status)
    ):
        # The snapshot contract permits only stop_transaction.
        raise PreparationError("SERIAL_STEP_FAILED")
    assertion = step.body_assertion
    if assertion is not None or step.extract:
        try:
            body = strict_json((response.body or b"").decode("utf-8"))
        except (ValueError, RecursionError):
            if assertion is not None:
                raise PreparationError("SERIAL_STEP_FAILED") from None
            raise PreparationError("SERIAL_EXTRACT_BODY_INVALID") from None
        if assertion is not None:
            actual = _object_path_value(body, assertion.path)
            if type(actual) is not type(assertion.equals) or actual != assertion.equals:
                raise PreparationError("SERIAL_STEP_FAILED")
        for name, selector in step.extract.items():
            extracted[name] = _extract_value(body, selector)

    return extracted


def prepare_next_serial_step(
    snapshot: SerialHttpScenarioSnapshot,
    responses: tuple[SerialHttpStepResponse, ...],
    *,
    data_values: Mapping[str, JsonValue] | None = None,
) -> PreparedSerialHttpStep | None:
    """Bind parameters for the next fixed step from an ordered, offline response prefix."""
    steps = snapshot.payload.steps
    completed = len(responses)
    if completed > len(steps):
        raise PreparationError("SERIAL_RESPONSE_PREFIX_INVALID")

    transaction: dict[str, JsonValue] = {}
    for step, response in zip(steps[:completed], responses, strict=True):
        transaction.update(serial_response_variables(step, response))

    if completed == len(steps):
        return None
    next_step = steps[completed]
    try:
        parameters = {
            name: transaction[_transaction_name(reference)]
            for name, reference in next_step.variables.items()
        }
    except KeyError:
        raise PreparationError("SERIAL_VARIABLE_MISSING") from None
    try:
        parameters.update(
            {name: data_values[column] for name, column in next_step.data_variables.items()}
        )
    except (KeyError, TypeError):
        raise PreparationError("SERIAL_DATA_VARIABLE_MISSING") from None
    bearer_parameter = next_step.synthetic_bearer_parameter
    if bearer_parameter is not None:
        value = parameters.pop(bearer_parameter)
        if type(value) is not str or value != _SYNTHETIC_BEARER:
            raise PreparationError("SERIAL_SYNTHETIC_BEARER_INVALID")
    return PreparedSerialHttpStep(
        next_step.snapshot,
        parameters,
        MappingProxyType(next_step.query_bindings.copy()),
        MappingProxyType(next_step.body_bindings.copy()),
        synthetic_bearer=bearer_parameter is not None,
        runtime_bearer_parameter=next_step.runtime_bearer_parameter,
    )


def validate_serial_http_scenario(
    assets: HttpDraftVersionStore, project_id: str, draft: SerialHttpScenarioDraft
) -> SerialHttpScenarioDraft:
    draft.check_project(project_id)
    resolved = []
    for step in draft.steps:
        key = (project_id, step.request_id, step.version, step.content_sha256)
        if (
            step.query_bindings
            or step.body_bindings
            or step.synthetic_bearer_parameter is not None
            or step.runtime_bearer_parameter is not None
        ):
            snapshot = assets.snapshot_published(*key)
            try:
                step.check_binding_targets(snapshot.payload)
            except PreparationError:
                raise HttpScenarioDraftVersionError("HTTP_SCENARIO_DRAFT_INVALID") from None
            reference = snapshot.payload.publication
        else:
            reference = assets.resolve_published(*key)
        resolved.append(
            SerialHttpScenarioStep(
                **reference.model_dump(),
                **step.model_dump(
                    include={
                        "on_failure",
                        "extract",
                        "variables",
                        "data_variables",
                        "query_bindings",
                        "body_bindings",
                        "synthetic_bearer_parameter",
                        "runtime_bearer_parameter",
                        "expected_status",
                        "body_assertion",
                    }
                ),
            )
        )
    return SerialHttpScenarioDraft(mode=draft.mode, steps=tuple(resolved))


class HttpScenarioDraftVersionStore:
    def __init__(self, rows: VersionRows, assets: HttpDraftVersionStore):
        self._rows = rows
        self._assets = assets

    def save(
        self, project_id: str, scenario_id: str, version: int, draft: SerialHttpScenarioDraft
    ) -> HttpScenarioDraftVersion:
        valid = validate_serial_http_scenario(self._assets, project_id, draft)
        content = canonical(valid.model_dump(mode="json")).encode()
        digest = hashlib.sha256(content).hexdigest()
        key = (project_id, scenario_id, str(version))
        try:
            existing = self._rows.insert(key, (digest, content))
        except (psycopg.Error, sqlite3.Error):
            raise HttpScenarioDraftVersionError("HTTP_SCENARIO_DRAFT_STORAGE_UNAVAILABLE") from None
        if existing is not None and existing != (digest, content):
            saved = self._decode(key, version, existing)
            # Apply legacy defaults while preserving JSON types in the comparison.
            if canonical(saved.draft.model_dump(mode="json")).encode() == content:
                return saved
            raise HttpScenarioDraftVersionError("HTTP_SCENARIO_DRAFT_VERSION_CONFLICT")
        return HttpScenarioDraftVersion(
            project_id=project_id,
            scenario_id=scenario_id,
            version=version,
            content_sha256=digest,
            draft=valid,
        )

    def read(self, project_id: str, scenario_id: str, version: int) -> HttpScenarioDraftVersion:
        key = (project_id, scenario_id, str(version))
        try:
            row = self._rows.select(key)
        except (psycopg.Error, sqlite3.Error):
            raise HttpScenarioDraftVersionError("HTTP_SCENARIO_DRAFT_STORAGE_UNAVAILABLE") from None
        if row is None:
            raise HttpScenarioDraftVersionError("HTTP_SCENARIO_DRAFT_VERSION_NOT_FOUND")
        return self._decode(key, version, row)

    def snapshot(
        self, project_id: str, scenario_id: str, version: int, content_sha256: str
    ) -> SerialHttpScenarioSnapshot:
        saved = self.read(project_id, scenario_id, version)
        if saved.content_sha256 != content_sha256:
            raise HttpScenarioDraftVersionError("HTTP_SCENARIO_DRAFT_REF_MISMATCH")
        steps = tuple(
            SerialHttpScenarioSnapshotStep(
                **step.model_dump(
                    include={
                        "on_failure",
                        "extract",
                        "variables",
                        "data_variables",
                        "query_bindings",
                        "body_bindings",
                        "synthetic_bearer_parameter",
                        "runtime_bearer_parameter",
                        "expected_status",
                        "body_assertion",
                    }
                ),
                snapshot=self._assets.snapshot_published(
                    project_id, step.request_id, step.version, step.content_sha256
                ),
            )
            for step in saved.draft.steps
        )
        try:
            payload = SerialHttpScenarioSnapshotPayload(
                project_id=saved.project_id,
                scenario_id=saved.scenario_id,
                version=saved.version,
                content_sha256=saved.content_sha256,
                mode=saved.draft.mode,
                steps=steps,
            )
        except ValueError:
            raise HttpScenarioDraftVersionError("HTTP_SCENARIO_DRAFT_VERSION_CORRUPT") from None
        return SerialHttpScenarioSnapshot(
            payload=payload, digest=checksum(payload.model_dump(mode="json"))
        )

    @staticmethod
    def _decode(key: VersionKey, version: int, row: VersionRow) -> HttpScenarioDraftVersion:
        project_id, scenario_id, _ = key
        digest, content = row
        try:
            if not isinstance(content, bytes) or hashlib.sha256(content).hexdigest() != digest:
                raise ValueError
            draft = SerialHttpScenarioDraft.model_validate(strict_json(content.decode("utf-8")))
            draft.check_project(project_id)
            return HttpScenarioDraftVersion(
                project_id=project_id,
                scenario_id=scenario_id,
                version=version,
                content_sha256=digest,
                draft=draft,
            )
        except (ValueError, RecursionError):
            raise HttpScenarioDraftVersionError("HTTP_SCENARIO_DRAFT_VERSION_CORRUPT") from None
