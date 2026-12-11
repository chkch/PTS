"""S002 Loop 1: H01–05, plus schema/input boundaries."""

import pytest
from pts_platform.http_spec.models import (
    ApprovedOverride,
    Header,
    HttpConfig,
    HttpRequestSpec,
    Layer,
    ProfileRef,
    ProfileVersion,
    SecretRef,
    Snapshot,
    checksum,
)
from pts_platform.http_spec.resolver import resolve_http
from pydantic import ValidationError


def request(**changes):
    return HttpRequestSpec.model_validate(
        dict(project_id="p1", request_id="api1", path="/orders") | changes
    )


def layer(scope, **config):
    return Layer(scope=scope, config=HttpConfig.model_validate(config))


def profile(config=None, version=1, project_id="p1", status="published"):
    config = HttpConfig.model_validate(config or {})
    ref = ProfileRef(
        asset_id="headers", version=version, content_sha256=checksum(config.model_dump(mode="json"))
    )
    return ProfileVersion(project_id=project_id, ref=ref, config=config, status=status)


def test_defaults_are_safe_for_non_idempotent_requests():
    result = resolve_http(
        request(method="POST"), (layer("environment", base_url="https://example.test"),)
    )
    assert result.payload.config.tls_verify is True
    assert result.payload.config.follow_redirects is False
    assert result.payload.config.retries == 0
    assert result.payload.config.connect_timeout_ms == 5000
    assert result.payload.config.request_timeout_ms == 30000


def test_precedence_is_fixed_even_if_layers_arrive_out_of_order():
    result = resolve_http(
        request(),
        (
            layer("api", request_timeout_ms=123),
            layer("environment", base_url="https://example.test", request_timeout_ms=456),
            layer("platform", request_timeout_ms=789),
        ),
    )
    assert result.payload.config.request_timeout_ms == 123
    assert next(s for s in result.payload.sources if s.field == "request_timeout_ms").scope == "api"


def test_precedence_duplicate_scope_is_rejected():
    with pytest.raises(ValueError, match="DUPLICATE_LAYER"):
        resolve_http(request(), (layer("api"), layer("api")))


def test_header_case_insensitive_tombstone_and_readd():
    result = resolve_http(
        request(),
        (
            layer(
                "project",
                base_url="https://example.test",
                headers=[{"name": "X-Test", "value": "a"}, {"name": "X-Remove", "value": "b"}],
            ),
            layer(
                "scenario",
                headers=[{"name": "x-test", "value": None}, {"name": "x-remove", "value": None}],
            ),
            layer("api", headers=[{"name": "X-TEST", "value": "c"}]),
        ),
    )
    assert [(h.name, h.value) for h in result.payload.config.headers] == [("x-test", "c")]
    assert (
        next(s for s in result.payload.sources if s.field == "header:x-remove").scope == "scenario"
    )


def test_header_secret_ref_is_preserved_without_resolution():
    secret = SecretRef(secret_id="api-key", version=2)
    result = resolve_http(
        request(),
        (
            layer(
                "environment",
                base_url="https://example.test",
                headers=[Header(name="X-API-Key", value=secret)],
            ),
        ),
    )
    assert result.payload.config.headers[0].value == secret
    assert "api-key" in result.model_dump_json()


@pytest.mark.parametrize(
    "bad",
    [
        {"name": "X-A\r\nInjected", "value": "x"},
        {"name": "X-A", "value": "a\r\nb"},
        {"name": "Authorization", "value": "plain-token"},
        {"name": "X-Custom", "value": "secret", "sensitive": True},
    ],
)
def test_header_invalid_or_plaintext_secret_is_rejected(bad):
    with pytest.raises(ValidationError):
        Header.model_validate(bad)


def test_header_duplicate_names_are_rejected():
    with pytest.raises(ValidationError):
        HttpConfig(headers=(Header(name="X-A", value="a"), Header(name="x-a", value="b")))


def test_profile_is_frozen_to_explicit_published_version():
    old = profile({"base_url": "https://example.test", "request_timeout_ms": 1000})
    new = profile({"base_url": "https://example.test", "request_timeout_ms": 2000}, version=2)
    result = resolve_http(request(), (Layer(scope="project", profiles=(old.ref,)),), (new, old))
    assert result.payload.config.request_timeout_ms == 1000
    assert result.payload.profile_versions == (old.ref,)


@pytest.mark.parametrize("kind", ["missing", "draft", "foreign", "digest", "duplicate"])
def test_profile_invalid_registry_is_rejected(kind):
    asset = profile({"base_url": "https://example.test"})
    registry = (asset,)
    ref = asset.ref
    if kind == "missing":
        registry = ()
    elif kind == "draft":
        registry = (profile({"base_url": "https://example.test"}, status="draft"),)
    elif kind == "foreign":
        registry = (profile({"base_url": "https://example.test"}, project_id="p2"),)
    elif kind == "digest":
        ref = ProfileRef(asset_id="headers", version=1, content_sha256="0" * 64)
    else:
        registry = (asset, asset)
    with pytest.raises(ValueError, match="PROFILE_"):
        resolve_http(request(), (Layer(scope="project", profiles=(ref,)),), registry)


def test_profile_corrupt_content_is_rejected():
    asset = profile({"base_url": "https://example.test"})
    corrupt = ProfileVersion(
        project_id="p1",
        status="published",
        ref=asset.ref,
        config=HttpConfig(base_url="https://other.test"),
    )
    with pytest.raises(ValueError, match="PROFILE_DIGEST_MISMATCH"):
        resolve_http(request(), (Layer(scope="project", profiles=(asset.ref,)),), (corrupt,))


def test_profile_inline_config_overrides_reference_with_provenance():
    asset = profile({"base_url": "https://example.test", "request_timeout_ms": 1000})
    result = resolve_http(
        request(),
        (
            Layer(
                scope="project", profiles=(asset.ref,), config=HttpConfig(request_timeout_ms=2000)
            ),
        ),
        (asset,),
    )
    assert result.payload.config.request_timeout_ms == 2000
    assert next(s for s in result.payload.sources if s.field == "base_url").profile == asset.ref
    assert (
        next(s for s in result.payload.sources if s.field == "request_timeout_ms").profile is None
    )


def test_override_requires_server_approval_bound_to_project_and_exact_content():
    override = layer("execution", base_url="https://example.test")
    for approval in [
        None,
        ApprovedOverride(
            approval_id="ok",
            project_id="p2",
            override_sha256=checksum(override.model_dump(mode="json")),
        ),
        ApprovedOverride(approval_id="ok", project_id="p1", override_sha256="0" * 64),
    ]:
        with pytest.raises(ValueError, match="APPROVAL_REQUIRED"):
            resolve_http(request(), (override,), approval=approval)
    approval = ApprovedOverride(
        approval_id="ok",
        project_id="p1",
        override_sha256=checksum(override.model_dump(mode="json")),
    )
    assert resolve_http(request(), (override,), approval=approval).payload.approval_id == "ok"


def test_snapshot_is_deterministic_immutable_and_verifiable():
    layers = (layer("environment", base_url="https://example.test"),)
    first = resolve_http(request(body_json='{"z": 1, "a": true}'), layers)
    second = resolve_http(request(body_json='{"a":true,"z":1}'), layers)
    assert first == second
    assert Snapshot.model_validate_json(first.model_dump_json()) == first
    with pytest.raises(ValidationError):
        first.payload.config.base_url = "https://changed.test"
    payload = first.model_dump(mode="json")
    payload["payload"]["config"]["tls_verify"] = False
    with pytest.raises(ValidationError, match="snapshot digest mismatch"):
        Snapshot.model_validate(payload)


def test_snapshot_content_changes_change_digest():
    first = resolve_http(request(), (layer("environment", base_url="https://example.test"),))
    second = resolve_http(request(), (layer("environment", base_url="https://other.test"),))
    assert first.digest != second.digest


@pytest.mark.parametrize(
    "changes",
    [
        {"connect_timeout_ms": 0},
        {"request_timeout_ms": "30"},
        {"tls_verify": "false"},
        {"retries": True},
        {"max_request_rps": 1000},
        {"base_url": "file:///tmp/file"},
        {"base_url": "https://user:password@example.test"},
        {"base_url": "https://example.test?a=b"},
    ],
)
def test_invalid_config_fails_closed(changes):
    with pytest.raises(ValidationError):
        HttpConfig.model_validate(changes)


@pytest.mark.parametrize("body", ['{"x":NaN}', '{"x":1,"x":2}', '{"x":1e999}', "not-json"])
def test_invalid_json_body_is_rejected(body):
    with pytest.raises(ValidationError):
        request(body_json=body)


def test_invalid_missing_base_url_is_rejected_at_resolution():
    with pytest.raises(ValueError, match="BASE_URL_REQUIRED"):
        resolve_http(request(), ())
