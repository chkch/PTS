"""Publish the operator-owned approval inventory for formal scheduling."""

import argparse
import os
from pathlib import Path

from pydantic import TypeAdapter

from pts_platform.datasets.models import ID
from pts_platform.execution_authorization import ExecutionApproval
from pts_platform.http_spec.models import strict_json
from pts_platform.project_membership import PostgresProjectMembership


def load_approvals(path: Path, project: str) -> tuple[ExecutionApproval, ...]:
    project = TypeAdapter(ID).validate_python(project)
    with path.open("rb") as source:
        raw = source.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("APPROVAL_INVENTORY_TOO_LARGE")
    approvals = TypeAdapter(tuple[ExecutionApproval, ...]).validate_python(
        strict_json(raw.decode("utf-8"))
    )
    if any(item.project_id != project for item in approvals) or len(
        {(item.environment, item.plan_sha256) for item in approvals}
    ) != len(approvals):
        raise ValueError("APPROVAL_INVENTORY_INVALID")
    return approvals


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project_id")
    parser.add_argument("approvals_file", type=Path)
    args = parser.parse_args()
    project = TypeAdapter(ID).validate_python(args.project_id)
    approvals = load_approvals(args.approvals_file, project)
    PostgresProjectMembership(os.environ["PTS_POSTGRES_DSN"]).replace_execution_approvals(
        project, approvals
    )


if __name__ == "__main__":
    main()
