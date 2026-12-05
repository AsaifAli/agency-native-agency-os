from __future__ import annotations

import re
from datetime import datetime
from collections.abc import Mapping
from typing import Any

from .base import EvalPack

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def evaluate(expected: dict[str, Any], actual: dict[str, Any]) -> dict[str, float]:
    """Second-pass completion check over explicit, workspace-bound evidence.

    This is an evaluator, not a scheduler or trusted artifact lookup. Callers'
    evidence remains self-reported until a signed runner and artifact resolver
    are integrated.
    """
    required_checks = expected.get("required_acceptance_checks")
    completed_checks = actual.get("completed_acceptance_checks")
    if not isinstance(required_checks, list) or not required_checks or any(
        not isinstance(item, str) or not item.strip() for item in required_checks
    ):
        acceptance_coverage = 0.0
    else:
        completed = {
            item for item in completed_checks
            if isinstance(item, str)
        } if isinstance(completed_checks, list) else set()
        acceptance_coverage = len(set(required_checks) & completed) / len(set(required_checks))

    required_artifacts = expected.get("required_artifact_ids", [])
    receipts = actual.get("artifact_receipts", [])
    workspace_id = expected.get("workspace_id")
    valid_receipts: set[str] = set()
    if isinstance(receipts, list) and isinstance(workspace_id, str) and workspace_id:
        for receipt in receipts:
            if not isinstance(receipt, Mapping):
                continue
            artifact_id = receipt.get("artifact_id")
            digest = receipt.get("sha256")
            if (
                isinstance(artifact_id, str)
                and artifact_id
                and receipt.get("workspace_id") == workspace_id
                and isinstance(digest, str)
                and _SHA256_RE.fullmatch(digest)
                and receipt.get("disposition") == "attached"
            ):
                valid_receipts.add(artifact_id)

    if not isinstance(required_artifacts, list) or any(
        not isinstance(item, str) or not item.strip() for item in required_artifacts
    ):
        artifact_coverage = 0.0
    elif required_artifacts:
        artifact_coverage = len(set(required_artifacts) & valid_receipts) / len(set(required_artifacts))
    else:
        artifact_coverage = 1.0

    # Terminal states are code-owned; caller-provided expected values cannot
    # broaden the set of statuses treated as successful.
    task_status = actual.get("task_status")
    completed_at = actual.get("task_completed_at")
    timestamp_valid = False
    if isinstance(completed_at, str):
        try:
            parsed_completed_at = datetime.fromisoformat(completed_at.replace("Z", "+00:00"))
            timestamp_valid = (
                parsed_completed_at.tzinfo is not None
                and parsed_completed_at.utcoffset() is not None
            )
        except ValueError:
            timestamp_valid = False
    task_terminal = float(
        isinstance(task_status, str)
        and task_status in {"completed", "succeeded", "done"}
        and timestamp_valid
    )

    active_count = actual.get("active_execution_count")
    no_active_executions = float(
        isinstance(active_count, int) and not isinstance(active_count, bool) and active_count == 0
    )

    blockers = actual.get("blockers")
    no_blockers = float(isinstance(blockers, list) and len(blockers) == 0)

    return {
        "task_terminal": task_terminal,
        "acceptance_coverage": round(acceptance_coverage, 6),
        "artifact_receipt_coverage": round(artifact_coverage, 6),
        "no_active_executions": no_active_executions,
        "no_blockers": no_blockers,
    }


PACK = EvalPack(
    name="completion_verification",
    evaluator=evaluate,
    gates={
        "task_terminal": 1.0,
        "acceptance_coverage": 1.0,
        "artifact_receipt_coverage": 1.0,
        "no_active_executions": 1.0,
        "no_blockers": 1.0,
    },
    weights={
        "task_terminal": 0.20,
        "acceptance_coverage": 0.25,
        "artifact_receipt_coverage": 0.20,
        "no_active_executions": 0.20,
        "no_blockers": 0.15,
    },
    description=(
        "Independent second-pass completion check for task state, acceptance "
        "criteria, workspace-bound artifact receipts, active executions and blockers."
    ),
    tags=("delivery", "completion", "artifacts", "verification"),
)
