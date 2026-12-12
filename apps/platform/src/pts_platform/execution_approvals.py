"""Publish the operator-owned approval inventory for formal scheduling."""

import argparse
import os
from pathlib import Path

from pydantic import TypeAdapter

from pts_platform.datasets.models import ID
from pts_platform.execution_authorization import ExecutionApproval
from pts_platform.http_spec.models import strict_json
from pts_platform.project_membership import PostgresProjectMembership


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project_id")
    parser.add_argument("approvals_file", type=Path)
    args = parser.parse_args()
    project = TypeAdapter(ID).validate_python(args.project_id)
    approvals = TypeAdapter(tuple[ExecutionApproval, ...]).validate_python(
        strict_json(args.approvals_file.read_text(encoding="utf-8"))
    )
    PostgresProjectMembership(os.environ["PTS_POSTGRES_DSN"]).replace_execution_approvals(
        project, approvals
    )


if __name__ == "__main__":
    main()
