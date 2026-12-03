import uuid

import pytest

from app.managed_agent_orchestration import validate_provider_orchestration_snapshot


def valid_snapshot():
    return {
        "provider_event_id": "sevt_123",
        "provider_session_id": "sesn_parent",
        "provider_event_type": "session.thread_created",
        "status": "created",
        "session_thread_id": "sthr_child",
        "workflow_run_id": None,
        "agent_name": "Research Specialist",
        "phase_id": None,
        "workflow_result_type": None,
        "outcome_id": None,
        "outcome_result": None,
        "outcome_iteration": None,
        "processed_at": None,
        "os_agent_id": str(uuid.uuid4()),
        "os_agent_version_id": str(uuid.uuid4()),
    }


def test_provider_orchestration_snapshot_accepts_valid_thread_event():
    snapshot = valid_snapshot()
    assert validate_provider_orchestration_snapshot(
        snapshot, expected_session_id="sesn_parent",
    ) == snapshot


@pytest.mark.parametrize("field,value", [
    ("provider_event_id", "bad/id"),
    ("provider_session_id", "sesn_other"),
    ("provider_event_type", "session.unknown"),
    ("status", "unknown"),
    ("session_thread_id", "bad/id"),
    ("workflow_run_id", "bad/id"),
    ("agent_name", "Research\nSpecialist"),
    ("phase_id", "bad/id"),
    ("workflow_result_type", "unknown"),
    ("workflow_result_type", ["completed"]),
    ("outcome_id", "bad/id"),
    ("outcome_result", "unknown"),
    ("outcome_result", ["satisfied"]),
    ("outcome_iteration", True),
    ("processed_at", "bad\nvalue"),
])
def test_provider_orchestration_snapshot_rejects_invalid_fields(field, value):
    snapshot = valid_snapshot()
    snapshot[field] = value
    with pytest.raises(ValueError):
        validate_provider_orchestration_snapshot(
            snapshot, expected_session_id="sesn_parent",
        )


def test_provider_orchestration_snapshot_allows_valid_thread_reference_on_workflow_event():
    snapshot = valid_snapshot()
    snapshot.update({
        "provider_event_type": "workflow_run.created",
        "status": "created",
        "workflow_run_id": "wrun_123",
    })
    assert validate_provider_orchestration_snapshot(
        snapshot, expected_session_id="sesn_parent",
    ) == snapshot


def test_provider_orchestration_snapshot_requires_paired_os_agent_identity():
    snapshot = valid_snapshot()
    snapshot["os_agent_version_id"] = None
    with pytest.raises(ValueError, match="identity"):
        validate_provider_orchestration_snapshot(
            snapshot, expected_session_id="sesn_parent",
        )


def test_provider_orchestration_snapshot_rejects_unexpected_fields():
    snapshot = valid_snapshot()
    snapshot["message_content"] = "must never be persisted"
    with pytest.raises(ValueError, match="shape"):
        validate_provider_orchestration_snapshot(
            snapshot, expected_session_id="sesn_parent",
        )
