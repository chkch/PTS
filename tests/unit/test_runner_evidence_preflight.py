import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "runner-evidence-preflight.py"


@pytest.fixture
def manifest():
    return {
        "schema_version": 1,
        "environment": "designated_deployment",
        "source_commit": "d" * 40,
        "runner_host": "host-a",
        "gateway_host": "host-b",
        "topology": "ref-layout",
        "authorized_target": "target-test",
        "normal_stop": "ref-normal",
        "lease_deadline_stop": "ref-deadline",
        "reconciliation": "ref-reconcile",
        "old_token_isolation": "ref-fencing",
    }


def run_preflight(tmp_path, content):
    path = tmp_path / "evidence.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(path)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_complete_designated_manifest_is_ready_only_for_review(tmp_path, manifest):
    result = run_preflight(tmp_path, json.dumps(manifest))
    assert result.returncode == 0
    assert result.stdout == "READY_FOR_REVIEW\n"


def test_single_host_simulation_cannot_qualify_with_distinct_role_aliases(tmp_path, manifest):
    manifest["environment"] = "single_host_simulation"
    result = run_preflight(tmp_path, json.dumps(manifest))
    assert result.returncode == 1
    assert result.stdout == "SIMULATION_ONLY\n"


def test_designated_deployment_requires_distinct_hosts(tmp_path, manifest):
    manifest["gateway_host"] = manifest["runner_host"]
    result = run_preflight(tmp_path, json.dumps(manifest))
    assert result.returncode == 1
    assert result.stdout == "INCOMPLETE\n- runner_host and gateway_host must be distinct\n"


@pytest.mark.parametrize(
    "field",
    [
        "schema_version",
        "environment",
        "source_commit",
        "runner_host",
        "gateway_host",
        "topology",
        "authorized_target",
        "normal_stop",
        "lease_deadline_stop",
        "reconciliation",
        "old_token_isolation",
    ],
)
def test_every_required_field_blocks_readiness(tmp_path, manifest, field):
    del manifest[field]
    result = run_preflight(tmp_path, json.dumps(manifest))
    assert result.returncode == 1
    assert result.stdout == f"INCOMPLETE\n- {field}\n"


@pytest.mark.parametrize(
    ("field", "invalid"),
    [
        ("schema_version", True),
        ("environment", "production"),
        ("source_commit", "main"),
        ("authorized_target", "https://internal.example"),
        ("reconciliation", " "),
        ("lease_deadline_stop", []),
        ("old_token_isolation", "ref-../raw-log"),
    ],
)
def test_invalid_values_are_rejected_without_echoing_them(tmp_path, manifest, field, invalid):
    manifest[field] = invalid
    result = run_preflight(tmp_path, json.dumps(manifest))
    assert result.returncode == 1
    assert result.stdout == f"INCOMPLETE\n- {field}\n"


@pytest.mark.parametrize(
    "content", ["{", "[]", '{"environment":"first","environment":"second"}', None]
)
def test_unusable_manifest_has_fixed_diagnostic(tmp_path, content):
    result = run_preflight(tmp_path, content)
    assert result.returncode == 1
    assert result.stdout == "INCOMPLETE\n- expected a readable JSON object with unique fields\n"
    assert result.stderr == ""


def test_unknown_fields_are_rejected_without_echoing_input(tmp_path, manifest):
    manifest["unexpected-example"] = "sensitive-example"
    result = run_preflight(tmp_path, json.dumps(manifest))
    assert result.returncode == 1
    assert result.stdout == "INCOMPLETE\n- unexpected fields\n"
    assert result.stderr == ""
