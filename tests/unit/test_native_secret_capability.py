"""Secret execution is opt-in and fits the unchanged bounded control channel."""

import pytest
from pts_platform.datasets.native_plan import validate_finite_http_snapshot
from pts_platform.http_spec.models import SecretRef
from pts_platform.http_spec.runtime import runtime_secret_references
from test_http_runtime import snapshot


def test_secret_reference_requires_explicit_finite_executor_capability():
    ref = SecretRef(secret_id="key", version=1)
    frozen = snapshot(config={"headers": [{"name": "x-api-key", "value": ref}]})
    with pytest.raises(ValueError, match="unsupported formal request settings"):
        validate_finite_http_snapshot(frozen)
    validate_finite_http_snapshot(frozen, secret_refs=True)
    assert runtime_secret_references(frozen) == {ref}


@pytest.mark.parametrize("kind", ["version", "count", "wire-bytes"])
def test_secret_sets_cannot_exceed_version_count_or_control_wire_budget(kind):
    headers = []
    count = 65 if kind == "count" else 64 if kind == "wire-bytes" else 1
    for index in range(count):
        name = ("密" * 126 + f"{index:02}") if kind == "wire-bytes" else f"key{index}"
        ref = SecretRef(secret_id=name, version=2**63 if kind == "version" else 1)
        headers.append({"name": f"x-key-{index}", "value": ref})
    frozen = snapshot(config={"headers": headers})
    with pytest.raises(ValueError, match="runtime secret"):
        validate_finite_http_snapshot(frozen, secret_refs=True)


def test_single_unicode_reference_and_effective_no_auth_are_preserved():
    ref = SecretRef(secret_id="密" * 128, version=1)
    frozen = snapshot(config={"headers": [{"name": "x-api-key", "value": ref}]})
    validate_finite_http_snapshot(frozen, secret_refs=True)
    no_auth = snapshot(
        config={"headers": [{"name": "authorization", "value": ref}], "auth": {"kind": "none"}}
    )
    assert runtime_secret_references(no_auth) == set()
