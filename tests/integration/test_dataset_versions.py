import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def test_publish_and_read_immutable_composition(tmp_path):
    def cli(*args):
        return subprocess.run(
            [
                str(Path(sys.executable).with_name("pts-dataset")),
                "--store",
                str(tmp_path / "versions.db"),
                *args,
            ],
            capture_output=True,
            text=True,
        )

    def source(name):
        (tmp_path / name).write_text(f"{name}\nprivate-{name}\n")
        return {
            "path": name,
            "definition": {
                "project_id": "p",
                "dataset_id": name,
                "version": 1,
                "format": "csv",
                "columns": [{"name": name}],
            },
        }

    manifest = {
        "base": source("account"),
        "inputs": [{**source("symbol"), "relation": {"columns": ["symbol"]}}],
        "dataset_id": "combined",
        "version": 1,
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, retry = pool.map(lambda _: cli("publish", str(path)), range(2))
    assert retry.returncode == 0, retry.stderr
    assert first.stdout == retry.stdout
    assert first.returncode == 0, first.stderr
    assert cli("publish", str(path)).stdout == first.stdout
    read = cli("read", "p", "combined", "1")
    result = json.loads(read.stdout)
    assert result["metadata"] == json.loads(first.stdout)
    assert result["preview"] == [{"account": "[REDACTED]", "symbol": "[REDACTED]"}]
    assert cli("read", "other", "combined", "1").returncode != 0
    (tmp_path / "symbol").write_text("symbol\nchanged\n")
    assert cli("publish", str(path)).returncode != 0
    assert cli("read", "p", "combined", "1").stdout == read.stdout
    manifest["version"] = 2
    path.write_text(json.dumps(manifest))
    (tmp_path / "symbol").write_text("wrong\nprivate-value\n")
    invalid = cli("publish", str(path))
    assert invalid.returncode != 0
    assert "private-value" not in invalid.stderr
    assert cli("read", "p", "combined", "2").returncode != 0
