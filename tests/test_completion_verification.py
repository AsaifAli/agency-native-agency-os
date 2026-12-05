from app.evaluation_service import evaluate


def _expected():
    return {
        "workspace_id": "workspace-a",
        "required_acceptance_checks": ["tests_pass", "handover_ready"],
        "required_artifact_ids": ["artifact-a"],
    }


def _actual():
    return {
        "task_status": "completed",
        "task_completed_at": "2026-12-05T08:00:00+00:00",
        "completed_acceptance_checks": ["tests_pass", "handover_ready"],
        "artifact_receipts": [{
            "artifact_id": "artifact-a",
            "workspace_id": "workspace-a",
            "sha256": "a" * 64,
            "disposition": "attached",
        }],
        "active_execution_count": 0,
        "blockers": [],
    }


def test_completion_verification_passes_only_with_all_required_evidence():
    result = evaluate("completion_verification", _expected(), _actual())

    assert result["passed"] is True
    assert result["metrics"] == {
        "task_terminal": 1.0,
        "acceptance_coverage": 1.0,
        "artifact_receipt_coverage": 1.0,
        "no_active_executions": 1.0,
        "no_blockers": 1.0,
    }


def test_completion_verification_fails_when_work_is_still_active_or_blocked():
    actual = _actual()
    actual["active_execution_count"] = 1
    actual["blockers"] = ["waiting for approval"]

    result = evaluate("completion_verification", _expected(), actual)

    assert result["passed"] is False
    assert result["gate_results"]["no_active_executions"]["passed"] is False
    assert result["gate_results"]["no_blockers"]["passed"] is False


def test_completion_verification_rejects_cross_workspace_or_unverified_artifact_receipts():
    actual = _actual()
    actual["artifact_receipts"][0]["workspace_id"] = "workspace-b"

    result = evaluate("completion_verification", _expected(), actual)

    assert result["passed"] is False
    assert result["metrics"]["artifact_receipt_coverage"] == 0.0


def test_completion_verification_fails_closed_on_vacuous_acceptance_criteria():
    expected = _expected()
    expected["required_acceptance_checks"] = []

    result = evaluate("completion_verification", expected, _actual())

    assert result["passed"] is False
    assert result["metrics"]["acceptance_coverage"] == 0.0


def test_completion_verification_rejects_bad_digest_and_non_attached_receipt():
    actual = _actual()
    actual["artifact_receipts"][0]["sha256"] = "not-a-digest"
    actual["artifact_receipts"][0]["disposition"] = "local_only"

    result = evaluate("completion_verification", _expected(), actual)

    assert result["passed"] is False
    assert result["metrics"]["artifact_receipt_coverage"] == 0.0
