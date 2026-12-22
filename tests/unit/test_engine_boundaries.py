"""Configuration boundary regressions for time/log budgets and fixture ports."""

import sys

import pytest
from pts_platform.engines.models import SmokeSpec
from pts_platform.engines.process import run_process
from pydantic import ValidationError


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), True, "1", 181])
def test_process_requires_finite_bounded_timeout_before_spawn(tmp_path, timeout):
    with pytest.raises(ValueError, match="PROCESS_CONFIGURATION_INVALID"):
        run_process((sys.executable, "-c", "pass"), tmp_path, timeout)


@pytest.mark.parametrize("budget", [0, -1, True, 1.5, 1048577])
def test_process_requires_integer_bounded_log_budget(tmp_path, budget):
    with pytest.raises(ValueError, match="PROCESS_CONFIGURATION_INVALID"):
        run_process((sys.executable, "-c", "pass"), tmp_path, 1, max_output_bytes=budget)


@pytest.mark.parametrize("port", [0, 80])
def test_fixture_url_cannot_select_zero_or_privileged_port(port):
    with pytest.raises(ValidationError, match="SMOKE_TARGET_NOT_ALLOWED"):
        SmokeSpec(engine="k6", url=f"http://127.0.0.1:{port}/v1/echo?namespace=x")


@pytest.mark.parametrize("extra", ["SSL_CERT_FILE=ca.pem", {"SSL_CERT_FILE": None}, {1: "ca.pem"}])
def test_process_accepts_only_a_mapping_of_strings_as_added_environment(tmp_path, extra):
    with pytest.raises(ValueError, match="PROCESS_CONFIGURATION_INVALID"):
        run_process((sys.executable, "-c", "pass"), tmp_path, 1, extra_env=extra)


@pytest.mark.parametrize(
    "extra",
    [
        {"NO_PROXY": ""},
        {"K6_NO_USAGE_REPORT": "false"},
        {"K6_INSECURE_SKIP_TLS_VERIFY": "true"},
        {"GODEBUG": "invalid"},
        {"SSL_CERT_FILE": "../other.pem"},
    ],
)
def test_authority_environment_cannot_override_process_safeguards(tmp_path, extra):
    with pytest.raises(ValueError, match="PROCESS_CONFIGURATION_INVALID"):
        run_process((sys.executable, "-c", "pass"), tmp_path, 1, extra_env=extra)


def test_process_passes_the_added_environment_to_the_engine(tmp_path):
    target = tmp_path / "seen"
    run_process(
        (
            sys.executable,
            "-c",
            "import os,sys;open(sys.argv[1],'w').write(os.environ['SSL_CERT_FILE'])",
            str(target),
        ),
        tmp_path,
        10,
        extra_env={"SSL_CERT_FILE": "ca.pem"},
    )
    assert target.read_text() == "ca.pem"
