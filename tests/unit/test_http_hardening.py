"""S002 final boundary regressions found during implementation review."""

import pytest
from pts_platform.http_spec.models import HttpConfig, ResolvedHttpRequest, Snapshot, checksum
from pts_platform.http_spec.runtime import RuntimeSigner, prepare_request
from pydantic import ValidationError
from test_http_runtime import snapshot
from test_http_secrets import SIGNER, TOKEN


@pytest.mark.parametrize(
    "url",
    [
        "https://example.test?",
        "https://example.test#",
        "https://${env.host}",
        "https://example%2etest",
        "https://example.test/%broken",
    ],
)
def test_invalid_fixed_base_url_cannot_hide_dynamic_origin_or_empty_query(url):
    with pytest.raises(ValidationError):
        HttpConfig(base_url=url)


@pytest.mark.parametrize(
    "field", ["base_url", "connect_timeout_ms", "request_timeout_ms", "tls_verify"]
)
def test_snapshot_requires_resolved_configuration_not_only_valid_digest(field):
    payload = snapshot().payload.model_dump(mode="json")
    payload["config"][field] = None
    with pytest.raises(ValidationError, match="resolved configuration"):
        Snapshot.model_validate({"payload": payload, "digest": checksum(payload)})


def test_snapshot_cannot_contain_header_tombstones_in_resolved_request():
    payload = snapshot().payload.model_dump(mode="json")
    payload["config"]["headers"] = [{"name": "X-A", "value": None}]
    with pytest.raises(ValidationError, match="resolved configuration"):
        ResolvedHttpRequest.model_validate(payload)


def test_secret_auth_replaces_inherited_authorization_without_reading_discarded_secret():
    other = TOKEN.model_copy(update={"secret_id": "discarded"})
    frozen = snapshot(
        config={
            "auth": {"kind": "bearer", "token": TOKEN},
            "headers": [{"name": "Authorization", "value": other}],
        }
    )

    def resolve(project_id, ref):
        assert ref == TOKEN
        return "token"

    assert (
        dict(prepare_request(frozen, {}, secret_resolver=resolve).headers)["authorization"]
        == "Bearer token"
    )


def test_signer_is_not_called_when_variable_rendering_fails():
    frozen = snapshot(config={"signer_ref": SIGNER}, path="/${data.missing}")

    def sign(_):
        pytest.fail("signer must not run before successful rendering")

    with pytest.raises(ValueError, match="VARIABLE_UNDEFINED"):
        prepare_request(frozen, {}, signer=RuntimeSigner(SIGNER, sign))


def test_runtime_signer_cannot_be_injected_without_frozen_signer_reference():
    with pytest.raises(ValueError, match="SIGNER_UNEXPECTED"):
        prepare_request(snapshot(), {}, signer=RuntimeSigner(SIGNER, lambda _: ()))
