"""Check a local, redacted P15/P16 cross-host evidence manifest."""

import argparse
import json
import re
from pathlib import Path

DESIGNATED = "designated_deployment"
SIMULATION = "single_host_simulation"
ALIAS = r"[a-z0-9][a-z0-9-]{0,47}"
FIELD_PATTERNS = {
    "environment": rf"{DESIGNATED}|{SIMULATION}",
    "source_commit": r"[0-9a-f]{40}",
    "runner_host": rf"host-{ALIAS}",
    "gateway_host": rf"host-{ALIAS}",
    "topology": rf"ref-{ALIAS}",
    "authorized_target": rf"target-{ALIAS}",
    "normal_stop": rf"ref-{ALIAS}",
    "lease_deadline_stop": rf"ref-{ALIAS}",
    "reconciliation": rf"ref-{ALIAS}",
    "old_token_isolation": rf"ref-{ALIAS}",
}


def unique_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("duplicate JSON field")
        fields[key] = value
    return fields


def manifest_issues(manifest):
    issues = []
    version = manifest.get("schema_version")
    if type(version) is not int or version != 1:
        issues.append("schema_version")
    for field, pattern in FIELD_PATTERNS.items():
        value = manifest.get(field)
        if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
            issues.append(field)
    if manifest.keys() - FIELD_PATTERNS.keys() - {"schema_version"}:
        issues.append("unexpected fields")
    return issues


def incomplete(issues):
    print("INCOMPLETE")
    for issue in issues:
        print(f"- {issue}")
    return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="path to the local JSON manifest")
    args = parser.parse_args()

    try:
        manifest = json.loads(
            args.manifest.read_text(encoding="utf-8"), object_pairs_hook=unique_fields
        )
    except (OSError, ValueError, RecursionError):
        return incomplete(["expected a readable JSON object with unique fields"])
    if not isinstance(manifest, dict):
        return incomplete(["expected a readable JSON object with unique fields"])
    if issues := manifest_issues(manifest):
        return incomplete(issues)
    if manifest["environment"] == SIMULATION:
        print("SIMULATION_ONLY")
        return 1
    if manifest["runner_host"] == manifest["gateway_host"]:
        return incomplete(["runner_host and gateway_host must be distinct"])
    print("READY_FOR_REVIEW")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
