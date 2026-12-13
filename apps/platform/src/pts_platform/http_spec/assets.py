"""Validated, immutable API draft versions keyed by project and request."""

import hashlib
import re
import sqlite3
from typing import Literal, Self

import psycopg
from pydantic import model_validator

from pts_platform.version_storage import VersionKey, VersionRow, VersionRows

from .draft import DraftError, HttpRequestDraft, validate_http_request_draft_edit
from .models import (
    ID,
    Contract,
    Digest,
    Layer,
    Positive,
    ResolvedHttpRequest,
    Snapshot,
    canonical,
    checksum,
    strict_json,
)
from .resolver import resolve_http

HTTP_ASSET_VERSION = re.compile(r"[1-9][0-9]{0,127}")


class HttpDraftVersion(Contract):
    version: Positive
    status: Literal["draft"] = "draft"
    content_sha256: Digest
    draft: HttpRequestDraft


class HttpDraftPublication(Contract):
    content_sha256: Digest


class HttpPublishedVersion(HttpDraftPublication):
    project_id: ID
    request_id: ID
    version: Positive
    status: Literal["published"] = "published"


class PublishedHttpRequest(ResolvedHttpRequest):
    publication: HttpPublishedVersion

    @model_validator(mode="after")
    def match_publication(self) -> Self:
        if (
            self.publication.project_id != self.spec.project_id
            or self.publication.request_id != self.spec.request_id
        ):
            raise ValueError("publication must match the resolved request")
        return self


class PublishedSnapshot(Snapshot):
    payload: PublishedHttpRequest


class HttpDraftVersionError(ValueError):
    """Input-independent errors from the saved draft store."""


class HttpDraftVersionStore:
    def __init__(self, rows: VersionRows, publications: VersionRows):
        self._rows = rows
        self._publications = publications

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
        row = self._select(self._rows, key)
        if row is None:
            raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_VERSION_NOT_FOUND")
        return self._decode(key, version, row)

    def publish(
        self, project_id: str, request_id: str, version: int, content_sha256: str
    ) -> HttpPublishedVersion:
        saved = self.read(project_id, request_id, version)
        if saved.content_sha256 != content_sha256:
            raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_REF_MISMATCH")

        key = (project_id, request_id, str(version))
        # Publish the digest only. The immutable draft row owns the content.
        marker = (saved.content_sha256, b"")
        try:
            existing = self._publications.insert(key, marker)
        except (psycopg.Error, sqlite3.Error):
            raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_STORAGE_UNAVAILABLE") from None
        if existing is not None and existing != marker:
            raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_VERSION_CORRUPT")
        return HttpPublishedVersion(
            project_id=project_id,
            request_id=request_id,
            version=version,
            content_sha256=saved.content_sha256,
        )

    def resolve_published(
        self, project_id: str, request_id: str, version: int, content_sha256: str
    ) -> HttpPublishedVersion:
        reference, _ = self._resolve_published(project_id, request_id, version, content_sha256)
        return reference

    def snapshot_published(
        self, project_id: str, request_id: str, version: int, content_sha256: str
    ) -> PublishedSnapshot:
        reference, draft = self._resolve_published(project_id, request_id, version, content_sha256)
        snapshot = resolve_http(draft.spec, (Layer(scope="api", config=draft.config),))
        payload = PublishedHttpRequest(**snapshot.payload.model_dump(), publication=reference)
        return PublishedSnapshot(payload=payload, digest=checksum(payload.model_dump(mode="json")))

    def _resolve_published(
        self, project_id: str, request_id: str, version: int, content_sha256: str
    ) -> tuple[HttpPublishedVersion, HttpRequestDraft]:
        key = (project_id, request_id, str(version))
        marker = self._select(self._publications, key)
        if marker is None:
            raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_PUBLICATION_NOT_FOUND")
        row = self._select(self._rows, key)
        if row is None:
            raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_VERSION_CORRUPT")
        saved = self._decode(key, version, row)
        if marker != (saved.content_sha256, b""):
            raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_VERSION_CORRUPT")
        if saved.content_sha256 != content_sha256:
            raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_REF_MISMATCH")
        reference = HttpPublishedVersion(
            project_id=project_id,
            request_id=request_id,
            version=version,
            content_sha256=content_sha256,
        )
        return reference, saved.draft

    @staticmethod
    def _select(rows: VersionRows, key: VersionKey) -> VersionRow | None:
        try:
            return rows.select(key)
        except (psycopg.Error, sqlite3.Error):
            raise HttpDraftVersionError("HTTP_REQUEST_DRAFT_STORAGE_UNAVAILABLE") from None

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
