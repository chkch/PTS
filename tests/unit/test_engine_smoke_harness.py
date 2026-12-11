"""Harness wiring with explicit fake binaries; real engines run in separate conformance."""

import json
import os

import pytest
from pts_platform.engines.smoke import run_smoke
from test_engine_contract import spec


def fake_binary(tmp_path, body, version="2.48.0"):
    binary = tmp_path / "fake-locust"
    binary.write_text(
        "#!/usr/bin/env python3\nimport sys,json\n"
        f'if "--version" in sys.argv:\n print("locust {version}");sys.exit(0)\n' + body + "\n"
    )
    binary.chmod(0o755)
    return binary


def test_harness_uses_fresh_private_artifacts_and_validated_summary(tmp_path):
    binary = fake_binary(
        tmp_path,
        'from pathlib import Path;Path("result.json").write_text('
        'json.dumps({"engine":"locust","requests":3,"failed":0}))',
    )
    directory = tmp_path / "work"
    result = run_smoke(spec("locust"), binary, directory)
    assert result.status == "COMPLETED" and result.requests == 3
    assert (directory / "locustfile.py").exists()
    assert os.stat(directory).st_mode & 0o777 == 0o700
    assert os.stat(directory / "result.json").st_mode & 0o777 == 0o600


def test_harness_missing_summary_never_passes_even_if_engine_exit_is_zero(tmp_path):
    result = run_smoke(spec("locust"), fake_binary(tmp_path, "pass"), tmp_path / "work")
    assert result.status == "FAILED" and result.error_code == "SUMMARY_MISSING"


def test_harness_rejects_stale_artifacts_in_existing_directory(tmp_path):
    directory = tmp_path / "work"
    directory.mkdir()
    (directory / "result.json").write_text(
        json.dumps({"engine": "locust", "requests": 3, "failed": 0})
    )
    with pytest.raises(ValueError, match="RUN_DIRECTORY_EXISTS"):
        run_smoke(spec("locust"), fake_binary(tmp_path, "pass"), directory)


def test_harness_wrong_engine_version_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="ENGINE_VERSION_MISMATCH"):
        run_smoke(spec("locust"), fake_binary(tmp_path, "pass", version="0.0.0"), tmp_path / "work")


def test_harness_partial_summary_is_inconclusive_execution_not_completed(tmp_path):
    binary = fake_binary(
        tmp_path,
        'from pathlib import Path;Path("result.json").write_text('
        'json.dumps({"engine":"locust","requests":1,"failed":0}))',
    )
    result = run_smoke(spec("locust"), binary, tmp_path / "work")
    assert result.status == "FAILED" and result.error_code == "METRICS_INCOMPLETE"
