"""Prepare transient runtime requests. Never executes requests or serializes secrets."""

import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from urllib.parse import quote, urlencode

from pydantic import JsonValue

from .models import (
    Header,
    HttpRequestSpec,
    ProfileRef,
    SecretRef,
    Snapshot,
    canonical,
    strict_json,
    validate_header_value,
)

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


@dataclass(frozen=True)
class RuntimeSigner:
    ref: ProfileRef
    sign: Callable[[RuntimeRequest], tuple[tuple[str, str], ...]] = field(repr=False)


SecretResolver = Callable[[str, SecretRef], str]


def runtime_secret_headers(snapshot):
    """Effective fixed references only; explicit auth supersedes inherited Authorization."""
    config = snapshot.payload.config
    headers = [
        (header.name, header.value, "")
        for header in config.headers
        if isinstance(header.value, SecretRef)
        and not (header.name == "authorization" and config.auth is not None)
    ]
    if config.auth is not None and config.auth.kind == "bearer":
        headers.append(("authorization", config.auth.token, "Bearer "))
    return tuple(headers)


def runtime_secret_references(snapshot):
    return frozenset(ref for _, ref, _ in runtime_secret_headers(snapshot))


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


def check_query_binding_targets(spec: HttpRequestSpec, names: Iterable[str]) -> None:
    counts = Counter(param.name for param in spec.query)
    if any(counts[name] != 1 for name in names):
        raise PreparationError("QUERY_BINDING_INVALID")


_JSON_SCALAR_TYPES = (str, bool, int, float)


def check_body_binding_target(body: JsonValue, name: str) -> None:
    if (
        re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", name) is None
        or not isinstance(body, dict)
        or type(body.get(name)) not in _JSON_SCALAR_TYPES
    ):
        raise PreparationError("BODY_BINDING_INVALID")


def prepare_request(
    snapshot: Snapshot,
    context: dict,
    *,
    secret_resolver: SecretResolver | None = None,
    signer: RuntimeSigner | None = None,
    query_values: Mapping[str, JsonValue] | None = None,
    body_binding: tuple[str, JsonValue] | None = None,
) -> RuntimeRequest:
    """Render, inject authorized secrets, then sign; no network or persistence."""
    spec, config = snapshot.payload.spec, snapshot.payload.config
    if config.signer_ref is not None:
        if signer is None:
            raise PreparationError("SIGNER_REQUIRED")
        if signer.ref != config.signer_ref:
            raise PreparationError("SIGNER_VERSION_MISMATCH")
    elif signer is not None:
        raise PreparationError("SIGNER_UNEXPECTED")

    query_values = query_values or {}
    if query_values:
        check_query_binding_targets(spec, query_values)

    secret_cache = {}

    def secret(ref):
        if secret_resolver is None:
            raise PreparationError("SECRET_RESOLVER_REQUIRED")
        if ref not in secret_cache:
            try:
                value = secret_resolver(spec.project_id, ref)
            except Exception:
                raise PreparationError("SECRET_ACCESS_DENIED") from None
            if not isinstance(value, str) or not value:
                raise PreparationError("SECRET_VALUE_INVALID")
            try:
                validate_header_value(value)
            except ValueError:
                raise PreparationError("SECRET_VALUE_INVALID") from None
            secret_cache[ref] = value
        return secret_cache[ref]

    path = quote(_text(spec.path, context, encode=True), safe="/%:@!$&'()*+,;=-._~")
    url = config.base_url + path
    if spec.query:
        try:
            url += "?" + urlencode(
                [
                    (
                        _text(param.name, context),
                        _scalar(query_values[param.name])
                        if param.name in query_values
                        else _text(param.value, context),
                    )
                    for param in spec.query
                ]
            )
        except UnicodeEncodeError:
            raise PreparationError("VARIABLE_TYPE") from None
    body = None
    body_template = strict_json(spec.body_json) if spec.body_json is not None else None
    if body_binding is not None:
        name, value = body_binding
        check_body_binding_target(body_template, name)
        if type(value) not in _JSON_SCALAR_TYPES:
            raise PreparationError("VARIABLE_TYPE")
        try:
            canonical(value).encode()
        except (TypeError, ValueError):
            raise PreparationError("VARIABLE_TYPE") from None
        # Render only the fixed template. The bound value is literal JSON.
        del body_template[name]
        rendered_body = _json(body_template, context)
        rendered_body[name] = value
        body = canonical(rendered_body).encode()
    elif spec.body_json is not None:
        body = canonical(_json(body_template, context)).encode()
    headers = {}
    for header in config.headers:
        # Explicit auth selection supersedes any inherited Authorization header.
        if header.name == "authorization" and config.auth is not None:
            continue
        value = (
            secret(header.value)
            if isinstance(header.value, SecretRef)
            else _text(header.value, context)
        )
        headers[header.name] = _header_value(value)
    if config.auth is not None and config.auth.kind == "bearer":
        headers["authorization"] = _header_value("Bearer " + secret(config.auth.token))
    prepared = RuntimeRequest(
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

    if signer is not None:
        try:
            added = signer.sign(prepared)
        except Exception:
            raise PreparationError("SIGNER_FAILED") from None
        try:
            if not isinstance(added, tuple):
                raise ValueError("invalid signing result")
            for name, value in added:
                name = Header(name=name, value=None).name
                if name in headers or not isinstance(value, str):
                    raise ValueError("invalid signing header")
                headers[name] = validate_header_value(value)
        except (TypeError, ValueError):
            raise PreparationError("SIGNER_HEADER_INVALID") from None
        prepared = replace(prepared, headers=tuple(sorted(headers.items())))
    return prepared
