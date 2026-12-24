"""Real token binding is explicit, ephemeral, bounded and distinct from offline fixtures."""

import json

import pytest
import test_serial_runtime as runtime_tests
from pts_platform.http_spec.runtime import PreparationError
from pts_platform.http_spec.scenarios import (
    SerialHttpStepResponse,
    prepare_next_serial_step,
    prepare_serial_http_request,
)
from pts_platform.serial_runtime import SerialTransaction
from pydantic import ValidationError

serial_snapshot = runtime_tests.serial_snapshot
BINDING = {
    "variables": {"auth": "${txn.token}"},
    "query_bindings": {},
    "runtime_bearer_parameter": "auth",
}


@pytest.mark.parametrize("token", ["private.runtime.token", "opaque_-~+/==", "a" * 8192])
def test_runtime_bearer_uses_only_declared_response_parameter_without_changing_snapshot(
    serial_snapshot, token
):
    frozen = serial_snapshot(last=BINDING)
    before = frozen.model_dump_json()
    runtime = SerialTransaction(frozen)
    runtime.prepare()
    response = SerialHttpStepResponse(
        True, json.dumps({"token": token, "other": "unmapped-private-marker"}).encode(), 200
    )
    runtime.observe(response)
    step = runtime.prepare()
    assert dict(step.request.headers)["authorization"] == "Bearer " + token
    assert step.request.url == "https://example.test/orders?id=fixed"
    assert "unmapped-private-marker" not in str(step.private_payload())
    assert token not in repr(step) and token not in before
    offline = prepare_next_serial_step(frozen, (response,))
    assert prepare_serial_http_request(offline).headers == step.request.headers
    assert frozen.model_dump_json() == before


@pytest.mark.parametrize(
    "token", ["", 0, False, {}, [], "Bearer token", "a b", "a\tb", "a\r\nb", "中文", "x" * 8193]
)
def test_invalid_runtime_bearer_stops_before_next_request_and_clears_values(serial_snapshot, token):
    runtime = SerialTransaction(serial_snapshot(last=BINDING))
    runtime.prepare()
    runtime.observe(SerialHttpStepResponse(True, json.dumps({"token": token}).encode(), 200))
    with pytest.raises(PreparationError, match="SERIAL_BEARER_INVALID"):
        runtime.prepare()
    assert runtime._variables == runtime._data == {}
    with pytest.raises(PreparationError, match="SERIAL_TRANSACTION_CLOSED"):
        runtime.prepare()


@pytest.mark.parametrize(
    "headers",
    [
        [{"name": "Authorization", "value": {"secret_id": "existing", "version": 2}}],
        [{"name": "authorization", "value": {"secret_id": "key", "version": 1}}],
    ],
)
def test_runtime_bearer_rejects_static_authorization_at_snapshot_boundary(serial_snapshot, headers):
    with pytest.raises(ValidationError, match="SERIAL_BEARER_CONFLICT"):
        serial_snapshot(last=BINDING, last_config={"headers": headers})


@pytest.mark.parametrize(
    "change",
    [
        {"runtime_bearer_parameter": None},
        {"runtime_bearer_parameter": "missing"},
        {"runtime_bearer_parameter": "${txn.token}"},
        {"query_bindings": {"auth": "id"}},
        {"synthetic_bearer_parameter": "auth"},
    ],
)
def test_runtime_bearer_requires_unique_explicit_binding_and_no_synthetic_fallback(
    serial_snapshot, change
):
    with pytest.raises(ValidationError):
        serial_snapshot(last=BINDING | change)


def test_data_bearer_type_is_checked_before_preparing_any_step(serial_snapshot):
    frozen = serial_snapshot(
        first={"data_variables": {"auth": "credential"}, "runtime_bearer_parameter": "auth"}
    )
    with pytest.raises(PreparationError, match="SERIAL_BEARER_INVALID"):
        SerialTransaction(frozen, data_values={"credential": 1})
    runtime = SerialTransaction(frozen, data_values={"credential": "private.data.token"})
    first = runtime.prepare()
    assert dict(first.request.headers)["authorization"] == "Bearer private.data.token"
    runtime.close()
    assert runtime._data == {}


def test_runtime_bearer_can_coexist_with_other_deferred_secret_headers(serial_snapshot):
    ref = {"secret_id": "api-key", "version": 1}
    frozen = serial_snapshot(
        last=BINDING, last_config={"headers": [{"name": "X-API-Key", "value": ref}]}
    )
    runtime = SerialTransaction(frozen)
    runtime.prepare()
    runtime.observe(SerialHttpStepResponse(True, b'{"token":"private.runtime.token"}', 200))
    step = runtime.prepare()
    assert dict(step.request.headers) == {
        "authorization": "Bearer private.runtime.token",
        "x-api-key": "pts-deferred-runtime-secret",
    }
    assert step.secret_headers == ({"name": "x-api-key", "ref": ref, "prefix": ""},)
