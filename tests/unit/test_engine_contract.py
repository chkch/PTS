"""Finite smoke capability and truthful completion contracts."""

import ast
import json

import pytest
from pts_platform.engines.compiler import capabilities, compile_smoke, validate_summary
from pts_platform.engines.models import SmokeSpec
from pydantic import ValidationError


def spec(engine="k6", **changes):
    return SmokeSpec.model_validate(
        dict(engine=engine, url="http://127.0.0.1:18080/v1/echo?namespace=test") | changes
    )


@pytest.mark.parametrize("engine", ["k6", "locust"])
def test_capabilities_do_not_claim_rps_tps_or_distributed(engine):
    value = capabilities(engine)
    assert value["protocols"] == ("http",)
    assert value["load_units"] == ("finite_iterations",)
    assert value["runtime_controls"] == ("stop",)
    assert value["distributed_modes"] == ()
    assert value["max_certified_capacity"] is None
    assert value["metrics_schema_version"] == "engine-native-summary/v1"


@pytest.mark.parametrize("control", ["pause", "dynamic_rps", "transaction_tps", "unknown"])
def test_capabilities_unsupported_controls_are_rejected(control):
    with pytest.raises(ValueError, match="ENGINE_CAPABILITY_UNSUPPORTED"):
        compile_smoke(spec(), controls=(control,))


@pytest.mark.parametrize("engine", ["k6", "locust"])
def test_compile_emits_correct_native_file_and_no_unresolved_tokens(engine):
    artifact = compile_smoke(
        spec(engine, method="POST", body_json='{"text":"quote\\" and \\n newline"}')
    )
    assert artifact.filename == ("script.js" if engine == "k6" else "locustfile.py")
    assert "${" not in artifact.source
    if engine == "locust":
        ast.parse(artifact.source)


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1:18080/v1/echo?namespace=a",
        "http://localhost:18080/v1/echo?namespace=a",
        "http://example.com/v1/echo?namespace=a",
        "http://127.0.0.1:18080/redirect?namespace=a",
        "http://127.0.0.1:18080/v1/echo",
        "http://user:pw@127.0.0.1:18080/v1/echo?namespace=a",
        "http://127.0.0.1:8000/v1/echo?namespace=a",
        "http://127.0.0.1:18080/v1/echo?namespace=a&namespace=b",
        "http://127.0.0.1:18080/v1/echo?namespace=a&secret=value",
    ],
)
def test_fixture_target_restrictions(url):
    with pytest.raises(ValidationError):
        spec(url=url)


@pytest.mark.parametrize(
    "changes",
    [
        {"iterations": 21},
        {"iterations": True},
        {"interval_ms": 1},
        {"headers": {}},
        {"mode": "rps"},
    ],
)
def test_bounded_smoke_schema_rejects_unsupported_configuration(changes):
    with pytest.raises(ValidationError):
        spec(**changes)


@pytest.mark.parametrize("engine", ["k6", "locust"])
def test_summary_requires_actual_counts_and_correct_engine(engine):
    content = json.dumps({"engine": engine, "requests": 3, "failed": 0})
    assert validate_summary(content, engine, 3, 0)["status"] == "COMPLETED"
    failed = json.dumps({"engine": engine, "requests": 3, "failed": 3})
    assert validate_summary(failed, engine, 3, 1)["status"] == "FAILED"
    assert validate_summary(failed, engine, 3, 1)["error_code"] == "HTTP_FAILURE"
    assert validate_summary(content, engine, 3, 99)["status"] == "FAILED"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"engine": "k6", "requests": 2, "failed": 0},
        {"engine": "locust", "requests": 3, "failed": 0},
        {"engine": "k6", "requests": True, "failed": 0},
        {"engine": "k6", "requests": 3, "failed": 4},
        {"engine": "k6", "requests": 3, "failed": -1},
    ],
)
def test_summary_missing_or_wrong_counts_never_pass(payload):
    assert validate_summary(json.dumps(payload), "k6", 3, 0)["status"] == "FAILED"


def test_summary_invalid_json_is_not_success():
    assert validate_summary("not json", "k6", 3, 0)["status"] == "FAILED"
