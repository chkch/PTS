"""Validation and immutable version storage for serial HTTP scenario drafts."""

import hashlib
import sqlite3
from typing import Annotated, Literal

import psycopg
from pydantic import Field

from pts_platform.version_storage import VersionKey, VersionRow, VersionRows

from .assets import HTTP_ASSET_VERSION, HttpDraftVersionStore, HttpPublishedVersion
from .models import ID, Contract, Digest, Positive, canonical, strict_json


class HttpScenarioDraftVersionError(ValueError):
    """Input-independent errors from scenario validation and version storage."""


class SerialHttpScenarioStep(HttpPublishedVersion):
    on_failure: Literal["stop_transaction"] = "stop_transaction"


class SerialHttpScenarioDraft(Contract):
    mode: Literal["serial"]
    steps: Annotated[tuple[SerialHttpScenarioStep, ...], Field(min_length=1, max_length=100)]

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


def validate_serial_http_scenario(
    assets: HttpDraftVersionStore, project_id: str, draft: SerialHttpScenarioDraft
) -> SerialHttpScenarioDraft:
    draft.check_project(project_id)
    resolved = []
    for step in draft.steps:
        reference = assets.resolve_published(
            project_id, step.request_id, step.version, step.content_sha256
        )
        resolved.append(
            SerialHttpScenarioStep(**reference.model_dump(), on_failure=step.on_failure)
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
            # Legacy rows omit the policy. Compare after applying defaults and retain their digest.
            if saved.draft == valid:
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
