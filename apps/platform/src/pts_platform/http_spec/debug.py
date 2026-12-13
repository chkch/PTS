"""One-shot HTTP debug against an operator-configured loopback Mock."""

import asyncio
from time import monotonic_ns
from typing import Annotated, Literal

import httpx
from pydantic import Field, StrictInt, StrictStr

from .draft import HttpRequestDraft
from .models import ID, Contract, Layer
from .resolver import ResolutionError, resolve_http
from .runtime import PreparationError, prepare_request

_FORWARD_HEADERS = {"accept", "content-type"}
_CONNECT_SECONDS = 1
_TOTAL_SECONDS = 3


class HttpDebugFixture(Contract):
    project_id: ID
    port: Annotated[StrictInt, Field(gt=0, le=65535)]
    path: Literal["/v1/echo", "/v1/verify"]
    namespace: Annotated[StrictStr, Field(pattern=r"^[a-z0-9-]{1,64}$")]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}{self.path}?namespace={self.namespace}"


class HttpDebugResult(Contract):
    method: Literal["GET", "POST"]
    status_code: int
    elapsed_ms: int
    assertion_passed: bool | None = None


class HttpDebugError(ValueError):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status


async def debug_http_request(
    draft: HttpRequestDraft, fixture: HttpDebugFixture, *, expected_status: int | None = None
) -> HttpDebugResult:
    try:
        snapshot = resolve_http(draft.spec, (Layer(scope="api", config=draft.config),))
        prepared = prepare_request(snapshot, {})
    except (ResolutionError, PreparationError):
        raise HttpDebugError(422, "HTTP_DEBUG_REQUEST_UNSUPPORTED") from None

    target = fixture.url
    if prepared.url != target:
        raise HttpDebugError(403, "HTTP_DEBUG_TARGET_DENIED")
    if prepared.method not in ("GET", "POST") or any(
        name not in _FORWARD_HEADERS or not value.isascii() or value != value.strip(" \t")
        for name, value in prepared.headers
    ):
        raise HttpDebugError(422, "HTTP_DEBUG_REQUEST_UNSUPPORTED")

    start = monotonic_ns()
    try:
        async with (
            asyncio.timeout(_TOTAL_SECONDS),
            httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(retries=0, trust_env=False),
                timeout=httpx.Timeout(_TOTAL_SECONDS, connect=_CONNECT_SECONDS),
                follow_redirects=False,
                trust_env=False,
            ) as client,
            client.stream(
                prepared.method, target, headers=prepared.headers, content=prepared.body
            ) as response,
        ):
            # Only response headers have arrived. Never consume the body or expose header values.
            return HttpDebugResult(
                method=prepared.method,
                status_code=response.status_code,
                elapsed_ms=(monotonic_ns() - start) // 1_000_000,
                assertion_passed=(
                    response.status_code == expected_status if expected_status is not None else None
                ),
            )
    except (TimeoutError, httpx.TimeoutException):
        raise HttpDebugError(504, "HTTP_DEBUG_TIMEOUT") from None
    except httpx.RequestError:
        raise HttpDebugError(502, "HTTP_DEBUG_TRANSPORT_FAILED") from None
