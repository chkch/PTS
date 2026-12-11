"""S002 Loop 2: typed JSON interpolation, URL encoding and header boundaries."""

import json

import pytest
from pts_platform.http_spec.models import HttpConfig, HttpRequestSpec, Layer
from pts_platform.http_spec.resolver import resolve_http
from pts_platform.http_spec.runtime import prepare_request


def snapshot(config=None, **changes):
    spec = HttpRequestSpec.model_validate(
        dict(
            project_id="p1",
            request_id="api1",
            path="/orders",
        )
        | changes
    )
    layer = Layer(
        scope="environment",
        config=HttpConfig.model_validate({"base_url": "https://example.test/v1"} | (config or {})),
    )
    return resolve_http(spec, (layer,))


def test_render_url_encodes_path_segments_and_duplicate_query_parameters():
    frozen = snapshot(
        path="/orders/${txn.id}",
        query=[
            {"name": "tag", "value": "${data.query}"},
            {"name": "tag", "value": "x/y"},
        ],
    )
    result = prepare_request(frozen, {"txn": {"id": "a/b ?#"}, "data": {"query": "a+b c&d"}})
    assert result.url == "https://example.test/v1/orders/a%2Fb%20%3F%23?tag=a%2Bb+c%26d&tag=x%2Fy"


@pytest.mark.parametrize("value", [5, True, None, [1, "x"], {"a": "b"}, 'a"b\\c'])
def test_render_json_full_placeholder_preserves_types(value):
    frozen = snapshot(body_json='{"value":"${data.value}"}')
    result = prepare_request(frozen, {"data": {"value": value}})
    assert json.loads(result.body) == {"value": value}


def test_render_json_embedded_text_escapes_without_string_splicing():
    result = prepare_request(
        snapshot(body_json='{"x":"prefix:${data.value}"}'), {"data": {"value": '"injected":true'}}
    )
    assert json.loads(result.body) == {"x": 'prefix:"injected":true'}


def test_render_context_is_not_evaluated_as_code_or_recursively_interpolated():
    result = prepare_request(
        snapshot(body_json='{"x":"${data.value}"}'), {"data": {"value": "${env.other}"}}
    )
    assert json.loads(result.body)["x"] == "${env.other}"


@pytest.mark.parametrize("template", ["${data.missing}", "${unknown.x}", "${fn.uuid()}", "${env.x"])
def test_render_missing_or_unsupported_variable_fails_closed(template):
    with pytest.raises(ValueError, match="VARIABLE|TEMPLATE"):
        prepare_request(snapshot(body_json=json.dumps({"x": template})), {"data": {}})


@pytest.mark.parametrize("value", [{"x": 1}, [1, 2], None])
def test_render_non_scalar_embedded_text_is_rejected(value):
    with pytest.raises(ValueError, match="VARIABLE_TYPE"):
        prepare_request(
            snapshot(body_json='{"x":"prefix:${data.value}"}'), {"data": {"value": value}}
        )


def test_render_header_value_is_validated_after_interpolation():
    frozen = snapshot(config={"headers": [{"name": "X-User", "value": "${session.name}"}]})
    assert (
        dict(prepare_request(frozen, {"session": {"name": "alice"}}).headers)["x-user"] == "alice"
    )
    with pytest.raises(ValueError, match="HEADER"):
        prepare_request(frozen, {"session": {"name": "a\r\nInjected: yes"}})


def test_render_never_mutates_snapshot_or_context_and_runtime_repr_hides_content():
    frozen = snapshot(body_json='{"x":"${session.token}"}')
    context = {"session": {"token": "runtime-only-value"}}
    before = frozen.model_dump_json()
    result = prepare_request(frozen, context)
    assert frozen.model_dump_json() == before
    assert context == {"session": {"token": "runtime-only-value"}}
    assert "runtime-only-value" not in before
    assert "runtime-only-value" not in repr(result)
    assert "example.test" not in repr(result)


def test_render_runtime_options_are_taken_from_frozen_configuration():
    result = prepare_request(
        snapshot(
            config={
                "connect_timeout_ms": 123,
                "request_timeout_ms": 456,
                "tls_verify": False,
                "follow_redirects": True,
                "retries": 2,
            }
        ),
        {},
    )
    assert (
        result.connect_timeout_ms,
        result.request_timeout_ms,
        result.tls_verify,
        result.follow_redirects,
        result.retries,
    ) == (123, 456, False, True, 2)


def test_render_nonfinite_context_is_rejected_without_echoing_value():
    with pytest.raises(ValueError, match="VARIABLE_TYPE"):
        prepare_request(
            snapshot(body_json='{"x":"${data.value}"}'), {"data": {"value": float("nan")}}
        )
