"""Prepare transient runtime requests. Never executes requests or serializes secrets."""

import re
from dataclasses import dataclass, field
from urllib.parse import quote, urlencode

from .models import Snapshot, canonical, strict_json, validate_header_value

TOKEN = re.compile(r"\$\{([^{}]*)\}")
VARIABLE = re.compile(r"(env|data|session|txn)(\.[A-Za-z_][A-Za-z0-9_]*)+")


class PreparationError(ValueError):
    """Stable error code; excludes input values and resolver exception messages."""


@dataclass(frozen=True)
class RuntimeRequest:
    method: str
    url: str = field(repr=False)
    headers: tuple[tuple[str, str], ...] = field(repr=False)
    body: bytes | None = field(repr=False)
    connect_timeout_ms: int = field(repr=False)
    request_timeout_ms: int = field(repr=False)
    tls_verify: bool = field(repr=False)
    follow_redirects: bool = field(repr=False)
    retries: int = field(repr=False)


def _lookup(expression: str, context):
    if VARIABLE.fullmatch(expression) is None:
        raise PreparationError("VARIABLE_UNSUPPORTED")
    value = context
    for part in expression.split("."):
        if not isinstance(value, dict) or part not in value:
            raise PreparationError("VARIABLE_UNDEFINED")
        value = value[part]
    # Copy through JSON so a rendered object never aliases the caller's context.
    try:
        return strict_json(canonical(value))
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise PreparationError("VARIABLE_TYPE") from None


def _scalar(value) -> str:
    if isinstance(value, str):
        return value
    if value is None or isinstance(value, (list, dict)):
        raise PreparationError("VARIABLE_TYPE")
    return canonical(value)


def _tokens(text):
    matches = list(TOKEN.finditer(text))
    if "${" in TOKEN.sub("", text):
        raise PreparationError("INVALID_TEMPLATE")
    return matches


def _text(text: str, context, encode=False) -> str:
    result = []
    offset = 0
    for match in _tokens(text):
        result.append(text[offset : match.start()])
        value = _scalar(_lookup(match.group(1), context))
        if encode and value in {".", ".."}:
            raise PreparationError("INVALID_PATH_VARIABLE")
        result.append(quote(value, safe="") if encode else value)
        offset = match.end()
    result.append(text[offset:])
    return "".join(result)


def _json(value, context):
    if isinstance(value, dict):
        # Object keys are schema, not dynamic expressions.
        if any("${" in key for key in value):
            raise PreparationError("VARIABLE_KEY_UNSUPPORTED")
        return {key: _json(item, context) for key, item in value.items()}
    if isinstance(value, list):
        return [_json(item, context) for item in value]
    if isinstance(value, str):
        matches = _tokens(value)
        if len(matches) == 1 and matches[0].span() == (0, len(value)):
            return _lookup(matches[0].group(1), context)
        return _text(value, context)
    return value


def _header_value(value: str) -> str:
    try:
        return validate_header_value(value)
    except ValueError:
        raise PreparationError("INVALID_HEADER_VALUE") from None


def prepare_request(snapshot: Snapshot, context: dict) -> RuntimeRequest:
    """Pure interpolation; secrets/signatures require their explicit runtime adapters."""
    spec, config = snapshot.payload.spec, snapshot.payload.config
    path = quote(_text(spec.path, context, encode=True), safe="/%:@!$&'()*+,;=-._~")
    url = config.base_url + path
    if spec.query:
        url += "?" + urlencode(
            [(_text(p.name, context), _text(p.value, context)) for p in spec.query]
        )
    body = (
        canonical(_json(strict_json(spec.body_json), context)).encode()
        if spec.body_json is not None
        else None
    )
    headers = {}
    for header in config.headers:
        if not isinstance(header.value, str):
            raise PreparationError("SECRET_RESOLVER_REQUIRED")
        headers[header.name] = _header_value(_text(header.value, context))
    if config.auth is not None:
        if config.auth.kind == "none":
            headers.pop("authorization", None)
        else:
            raise PreparationError("SECRET_RESOLVER_REQUIRED")
    if config.signer_ref is not None:
        raise PreparationError("SIGNER_REQUIRED")
    return RuntimeRequest(
        method=spec.method,
        url=url,
        headers=tuple(sorted(headers.items())),
        body=body,
        connect_timeout_ms=config.connect_timeout_ms,
        request_timeout_ms=config.request_timeout_ms,
        tls_verify=config.tls_verify,
        follow_redirects=config.follow_redirects,
        retries=config.retries,
    )
