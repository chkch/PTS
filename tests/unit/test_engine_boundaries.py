"""Configuration boundary regressions for time/log budgets and fixture ports."""

import sys

import pytest
from pts_platform.engines.models import SmokeSpec
from pts_platform.engines.process import run_process
from pydantic import ValidationError


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf"), True, "1", 31])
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
