"""Validated, immutable API draft versions keyed by project and request."""

import hashlib
import sqlite3
from typing import Literal

import psycopg

from pts_platform.version_storage import VersionKey, VersionRow, VersionRows

from .draft import DraftError, HttpRequestDraft, validate_http_request_draft_edit
from .models import Contract, Digest, Positive, canonical, strict_json


class HttpDraftVersion(Contract):
    version: Positive
    status: Literal["draft"] = "draft"
    content_sha256: Digest
    draft: HttpRequestDraft


class HttpDraftVersionError(ValueError):
    """Input-independent errors from the saved draft store."""


class HttpDraftVersionStore:
    def __init__(self, rows: VersionRows):
        self._rows = rows

    def save(
        self, project_id: str, request_id: str, version: int, draft: HttpRequestDraft
    ) -> HttpDraftVersion:
        if draft.spec.request_id != request_id:
            raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_INVALID")
        try:
            validate_http_request_draft_edit(project_id, draft)
        except DraftError as exc:
            raise HttpDraftVersionError(str(exc)) from None
        content = canonical(draft.model_dump(mode="json")).encode()
        checksum = hashlib.sha256(content).hexdigest()
        key = (project_id, request_id, str(version))
        try:
            existing = self._rows.insert(key, (checksum, content))
        except (psycopg.Error, sqlite3.Error):
            raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_STORAGE_UNAVAILABLE") from None
        if existing is not None and existing != (checksum, content):
            self._decode(key, version, existing)
            raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_VERSION_CONFLICT")
        return HttpDraftVersion(version=version, content_sha256=checksum, draft=draft)

    def read(self, project_id: str, request_id: str, version: int) -> HttpDraftVersion:
        key = (project_id, request_id, str(version))
        try:
            row = self._rows.select(key)
        except (psycopg.Error, sqlite3.Error):
            raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_STORAGE_UNAVAILABLE") from None
        if row is None:
            raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_VERSION_NOT_FOUND")
        return self._decode(key, version, row)

    @staticmethod
    def _decode(key: VersionKey, version: int, row: VersionRow) -> HttpDraftVersion:
        project_id, request_id, _ = key
        checksum, content = row
        try:
            if not isinstance(content, bytes) or hashlib.sha256(content).hexdigest() != checksum:
                raise ValueError
            draft = HttpRequestDraft.model_validate(strict_json(content.decode("utf-8")))
            if draft.spec.request_id != request_id:
                raise ValueError
            validate_http_request_draft_edit(project_id, draft)
            return HttpDraftVersion(version=version, content_sha256=checksum, draft=draft)
        except (ValueError, RecursionError):
            raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_VERSION_CORRUPT") from None
