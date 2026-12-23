"""A failed density stage must persist evidence and prevent further load."""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest


@pytest.fixture
def cli(monkeypatch, tmp_path):
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location("density_cli", scripts / "engine-ws-density.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module.platform, "system", lambda: "Linux")
    monkeypatch.setattr(
        module.subprocess,
        "check_output",
        lambda *args, **kwargs: "fixture\n" if kwargs.get("text") else b"source-diff",
    )
    return module


@pytest.mark.parametrize("verdict", ["FAIL", "INCONCLUSIVE"])
def test_first_failure_stops_ladder_and_seals_partial_report(cli, monkeypatch, tmp_path, verdict):
    monkeypatch.setattr(
        sys,
        "argv",
        ["density", "--connections", "1000,5000", "--repeats", "3"],
    )
    calls = []

    def failure(root, connections, secure, args, repetition):
        calls.append((connections, secure, repetition))
        (root / "raw.log").write_bytes(b"original evidence\n")
        return {"name": "first", "verdict": verdict, "reason": "RATE_DEVIATION"}

    monkeypatch.setattr(cli, "run_one", failure)
    assert cli.main() == 1
    assert calls == [(1000, False, 1)]
    root = next((tmp_path / ".local/poc").iterdir())
    report = json.loads((root / "report.json").read_text())
    assert not report["passed"] and not report["scale_certified"] and not report["s03_complete"]
    assert report["records"][0]["verdict"] == verdict
    for line in (root / "SHA256SUMS").read_text().splitlines():
        expected, filename = line.split("  ", 1)
        assert hashlib.sha256((root / filename).read_bytes()).hexdigest() == expected


@pytest.mark.parametrize("selection", ["", "5000,1000", "1000,1000", "1000,9999", "x"])
def test_invalid_stage_order_cannot_launch_engine(cli, selection):
    with pytest.raises(cli.argparse.ArgumentTypeError):
        cli.stages(selection)
