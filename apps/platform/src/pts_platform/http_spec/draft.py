"""Convert literal URL or cURL text into an S002 draft without executing it."""

import re
from ipaddress import IPv6Address
from urllib.parse import SplitResult, parse_qsl, urlsplit

from .models import Contract, Header, HttpConfig, HttpRequestSpec, QueryParam

_HTTP_URL = re.compile(r"https?://", re.IGNORECASE | re.ASCII)
_DNS_LABEL = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
_HOST = re.compile(rf"{_DNS_LABEL}(?:\.{_DNS_LABEL})*\.?")
_BAD_ESCAPE = re.compile(r"%(?![0-9a-fA-F]{2})")
_BODY_OPTIONS = {"-d", "--data", "--data-raw", "--data-binary", "--json"}
_OPTIONS = _BODY_OPTIONS | {"--url", "-X", "--request", "-H", "--header"}
_UNSUPPORTED_HEADERS = {"host", "content-length", "transfer-encoding"}


class HttpRequestDraft(Contract):
    spec: HttpRequestSpec
    config: HttpConfig


class DraftError(ValueError):
    """A draft the current HTTP model cannot represent."""


def parse_http_request_draft(project_id: str, request_id: str, source: str) -> HttpRequestDraft:
    """Build an API-layer draft from literal input with an input-independent error."""
    try:
        source.encode("utf-8")
        if any(ord(char) < 32 and char not in "\t\r\n" or ord(char) == 127 for char in source):
            raise ValueError
        text = source.strip(" \t\r\n")
        if _HTTP_URL.match(text):
            draft = _build_draft(project_id, request_id, text, "GET", [], None)
        else:
            draft = _parse_curl(project_id, request_id, text)
        _validate_literal_draft(draft)
        return draft
    except (ValueError, RecursionError):
        raise DraftError("HTTP_REQUEST_DRAFT_INVALID") from None


def validate_http_request_draft_edit(project_id: str, draft: HttpRequestDraft) -> None:
    """Validate an edited API-layer draft without requesting any runtime resources."""
    spec, config = draft.spec, draft.config
    try:
        if (
            spec.project_id != project_id
            or config.base_url is None
            or config.model_dump(exclude={"base_url", "headers"}, exclude_none=True)
            or any(header.name in _UNSUPPORTED_HEADERS for header in config.headers)
        ):
            raise ValueError
        if _split_draft_url(config.base_url + spec.path).path != spec.path:
            raise ValueError
        _validate_literal_draft(draft)
    except (ValueError, RecursionError):
        raise DraftError("HTTP_REQUEST_DRAFT_INVALID") from None


def _validate_literal_draft(draft: HttpRequestDraft) -> None:
    # S002 would otherwise interpret literal values as templates. JSON serialization
    # also rejects lone surrogates decoded out of JSON escapes.
    serialized = draft.model_dump_json(exclude={"spec": {"project_id", "request_id"}})
    if "${" in serialized:
        raise ValueError


def _split_draft_url(url: str) -> SplitResult:
    if (
        not _HTTP_URL.match(url)
        or "#" in url
        or "\\" in url
        or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)
        or _BAD_ESCAPE.search(url)
    ):
        raise ValueError
    parsed = urlsplit(url)
    host = parsed.hostname
    if not host or parsed.username is not None:
        raise ValueError
    port = parsed.port  # Validates the port range and its syntax.
    if parsed.netloc.startswith("["):
        IPv6Address(host)
        if "%" in host or not re.fullmatch(r"\[[^\]]+\](?::[0-9]+)?", parsed.netloc):
            raise ValueError
    elif not _HOST.fullmatch(parsed.netloc.partition(":")[0]) or len(host.rstrip(".")) > 253:
        raise ValueError
    elif parsed.netloc.endswith(":"):
        raise ValueError
    if port == 0:
        raise ValueError

    if any(segment in {".", ".."} for segment in parsed.path.split("/")):
        raise ValueError
    return parsed


def _build_draft(
    project_id: str,
    request_id: str,
    url: str,
    method: str,
    headers: list[Header],
    body: str | None,
) -> HttpRequestDraft:
    parsed = _split_draft_url(url)
    query = tuple(
        QueryParam(name=name, value=value)
        for name, value in parse_qsl(parsed.query, keep_blank_values=True, errors="strict")
    )
    return HttpRequestDraft(
        spec=HttpRequestSpec(
            project_id=project_id,
            request_id=request_id,
            method=method,
            path=parsed.path or "/",
            query=query,
            body_json=body,
        ),
        config=HttpConfig(base_url=f"{parsed.scheme}://{parsed.netloc}", headers=tuple(headers)),
    )


def _parse_curl(project_id: str, request_id: str, text: str) -> HttpRequestDraft:
    tokens = iter(_curl_words(text))
    if next(tokens, None) != "curl":
        raise ValueError

    url = method = body = None
    headers: list[Header] = []
    json_flag = False
    for token in tokens:
        if token.startswith("-"):
            if token.startswith("--"):
                option, attached, value = token.partition("=")
            else:
                option, value = token[:2], token[2:]
                attached = value
            if option not in _OPTIONS:
                raise ValueError
            if not attached:
                value = next(tokens, "")
            if not value:
                raise ValueError
        else:
            option, value = "--url", token

        if option == "--url" and url is None:
            url = value
        elif option in {"-X", "--request"} and method is None:
            method = value
        elif option in {"-H", "--header"}:
            name, separator, header_value = value.partition(":")
            if not separator or not header_value.strip(" \t") or value.startswith("@"):
                raise ValueError
            header = Header(name=name, value=header_value.lstrip(" \t"))
            if header.name in _UNSUPPORTED_HEADERS:
                raise ValueError
            headers.append(header)
        elif option in _BODY_OPTIONS and body is None and not value.startswith("@"):
            body = value
            json_flag = option == "--json"
        else:
            raise ValueError

    if url is None:
        raise ValueError
    parsed = urlsplit(url)
    # Curl expands braces/brackets even inside shell quotes. An IPv6 authority
    # is allowed, while raw braces/brackets in the request path or query are not.
    if any(char in parsed.path + parsed.query for char in "{}[]"):
        raise ValueError
    if body is not None:
        names = {header.name for header in headers}
        if "content-type" not in names:
            content_type = "application/json" if json_flag else "application/x-www-form-urlencoded"
            headers.append(Header(name="content-type", value=content_type))
        if json_flag and "accept" not in names:
            headers.append(Header(name="accept", value="application/json"))
    return _build_draft(
        project_id, request_id, url, method or ("POST" if body else "GET"), headers, body
    )


def _curl_words(text: str) -> list[str]:
    """Read literal POSIX words, rejecting operators and shell expansion."""
    words: list[str] = []
    word: list[str] = []
    quote = ""
    active = False
    chars = iter(range(len(text)))
    for index in chars:
        char = text[index]
        if char == quote:
            quote = ""
        elif char == "\\" and quote != "'":
            following = text[index + 1 : index + 2]
            if not following:
                raise ValueError
            if following == "\n" or text[index + 1 : index + 3] == "\r\n":
                next(chars)
                if following == "\r":
                    next(chars)
            elif not quote or following in '\\"$`':
                word.append(following)
                next(chars)
                active = True
            else:
                word.append(char)
        elif quote:
            if quote == '"' and char in "$`":
                raise ValueError
            word.append(char)
        elif char in "'\"":
            quote = char
            active = True
        elif char in " \t":
            if active:
                words.append("".join(word))
                word.clear()
                active = False
        elif char in "\r\n|&;<>()[]{}*$`?#!":
            raise ValueError
        else:
            word.append(char)
            active = True
    if quote:
        raise ValueError
    if active:
        words.append("".join(word))
    return words
