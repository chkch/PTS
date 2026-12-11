"""S002 Loop 3: runtime authorization delegation and sign-after-render contract."""

import hashlib
import hmac

import pytest
from pts_platform.http_spec.models import ProfileRef, SecretRef
from pts_platform.http_spec.runtime import prepare_request
from test_http_runtime import snapshot

TOKEN = SecretRef(secret_id="token", version=2)
SIGNER = ProfileRef(asset_id="hmac-test", version=1, content_sha256="a" * 64)


def test_secret_resolver_receives_project_and_exact_version_and_snapshot_stays_clean():
    frozen = snapshot(config={"headers": [{"name": "X-API-Key", "value": TOKEN}]})
    calls = []

    def secrets(project_id, ref):
        calls.append((project_id, ref))
        return "runtime-secret"

    result = prepare_request(frozen, {}, secret_resolver=secrets)
    assert calls == [("p1", TOKEN)]
    assert dict(result.headers)["x-api-key"] == "runtime-secret"
    assert "runtime-secret" not in frozen.model_dump_json()
    assert "runtime-secret" not in repr(result)


def test_secret_resolver_is_required_and_errors_are_sanitized():
    frozen = snapshot(config={"headers": [{"name": "X-API-Key", "value": TOKEN}]})
    with pytest.raises(ValueError, match="SECRET_RESOLVER_REQUIRED"):
        prepare_request(frozen, {})

    def denied(project_id, ref):
        raise PermissionError("must-not-leak-this-value")

    with pytest.raises(ValueError, match="SECRET_ACCESS_DENIED") as error:
        prepare_request(frozen, {}, secret_resolver=denied)
    assert "must-not-leak" not in str(error.value)


@pytest.mark.parametrize("bad", [None, b"bytes", 123, "bad\r\nheader"])
def test_secret_invalid_values_are_rejected_without_echoing_them(bad):
    frozen = snapshot(config={"headers": [{"name": "X-API-Key", "value": TOKEN}]})
    with pytest.raises(ValueError, match="SECRET_VALUE_INVALID"):
        prepare_request(frozen, {}, secret_resolver=lambda *_: bad)


def test_auth_bearer_uses_runtime_secret_and_noauth_does_not_resolve_removed_header():
    bearer = snapshot(config={"auth": {"kind": "bearer", "token": TOKEN}})
    assert (
        dict(prepare_request(bearer, {}, secret_resolver=lambda *_: "token-value").headers)[
            "authorization"
        ]
        == "Bearer token-value"
    )
    anonymous = snapshot(
        config={
            "headers": [{"name": "Authorization", "value": TOKEN}],
            "auth": {"kind": "none"},
        }
    )

    def forbidden(*_):
        pytest.fail("explicit no-auth must remove header before secret lookup")

    assert "authorization" not in dict(
        prepare_request(anonymous, {}, secret_resolver=forbidden).headers
    )


def test_secret_references_are_cached_only_within_one_preparation():
    calls = []
    frozen = snapshot(
        config={
            "headers": [
                {"name": "X-A", "value": TOKEN},
                {"name": "X-B", "value": TOKEN},
            ]
        }
    )

    def secrets(*_):
        calls.append(1)
        return "secret"

    prepare_request(frozen, {}, secret_resolver=secrets)
    assert len(calls) == 1
    prepare_request(frozen, {}, secret_resolver=secrets)
    assert len(calls) == 2


def test_signer_observes_final_url_body_and_secret_headers_once():
    from pts_platform.http_spec.runtime import RuntimeSigner

    seen = []
    frozen = snapshot(
        config={
            "headers": [{"name": "X-API-Key", "value": TOKEN}],
            "signer_ref": SIGNER,
        },
        method="POST",
        path="/orders/${txn.id}",
        body_json='{"count":"${data.count}"}',
    )

    def sign(prepared):
        seen.append(prepared)
        assert prepared.url == "https://example.test/v1/orders/a%2Fb"
        assert prepared.body == b'{"count":3}'
        assert dict(prepared.headers)["x-api-key"] == "runtime-secret"
        payload = prepared.method.encode() + prepared.url.encode() + prepared.body
        return (("X-Signature", hmac.new(b"test-key", payload, hashlib.sha256).hexdigest()),)

    result = prepare_request(
        frozen,
        {"txn": {"id": "a/b"}, "data": {"count": 3}},
        secret_resolver=lambda *_: "runtime-secret",
        signer=RuntimeSigner(SIGNER, sign),
    )
    assert len(seen) == 1
    assert len(dict(result.headers)["x-signature"]) == 64
    assert "x-signature" not in dict(seen[0].headers)
    assert "runtime-secret" not in frozen.model_dump_json()


def test_signer_missing_or_wrong_version_is_rejected():
    from pts_platform.http_spec.runtime import RuntimeSigner

    frozen = snapshot(config={"signer_ref": SIGNER})
    with pytest.raises(ValueError, match="SIGNER_REQUIRED"):
        prepare_request(frozen, {})
    wrong = ProfileRef(asset_id="hmac-test", version=2, content_sha256="a" * 64)
    with pytest.raises(ValueError, match="SIGNER_VERSION_MISMATCH"):
        prepare_request(frozen, {}, signer=RuntimeSigner(wrong, lambda _: ()))


@pytest.mark.parametrize(
    "extra",
    [
        (("Bad\r\nName", "a"),),
        (("X-A", "bad\r\nvalue"),),
        (("X-A", "one"), ("x-a", "two")),
        (("X-Existing", "replacement"),),
    ],
)
def test_signer_invalid_or_conflicting_output_is_rejected(extra):
    from pts_platform.http_spec.runtime import RuntimeSigner

    frozen = snapshot(
        config={"signer_ref": SIGNER, "headers": [{"name": "X-Existing", "value": "original"}]}
    )
    with pytest.raises(ValueError, match="SIGNER_HEADER_INVALID"):
        prepare_request(frozen, {}, signer=RuntimeSigner(SIGNER, lambda _: extra))


def test_signer_exceptions_do_not_leak_values():
    from pts_platform.http_spec.runtime import RuntimeSigner

    def broken(_):
        raise RuntimeError("sensitive-signing-key")

    with pytest.raises(ValueError, match="SIGNER_FAILED") as error:
        prepare_request(
            snapshot(config={"signer_ref": SIGNER}), {}, signer=RuntimeSigner(SIGNER, broken)
        )
    assert "sensitive-signing-key" not in str(error.value)
