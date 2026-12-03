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


@pytest.mark.parametrize("field,value", [
    ("provider_event_type", "workflow_run.created"),
    ("provider_event_type", "workflow_run.phase_started"),
])
def test_provider_orchestration_workflow_events_require_their_identity(field, value):
    snapshot = valid_snapshot()
    snapshot.update({
        field: value,
        "status": "created" if value.endswith(".created") else "phase_started",
    })
    with pytest.raises(ValueError, match="workflow"):
        validate_provider_orchestration_snapshot(
            snapshot, expected_session_id="sesn_parent",
        )


def test_provider_orchestration_phase_event_requires_phase_identity():
    snapshot = valid_snapshot()
    snapshot.update({
        "provider_event_type": "workflow_run.phase_started",
        "status": "phase_started",
        "workflow_run_id": "wrun_123",
    })
    with pytest.raises(ValueError, match="phase"):
        validate_provider_orchestration_snapshot(
            snapshot, expected_session_id="sesn_parent",
        )


@pytest.mark.parametrize("field,value", [
    ("outcome_result", "satisfied"),
    ("outcome_iteration", 1),
    ("workflow_result_type", "completed"),
])
def test_provider_orchestration_rejects_cross_domain_attribution(field, value):
    snapshot = valid_snapshot()
    snapshot[field] = value
    with pytest.raises(ValueError):
        validate_provider_orchestration_snapshot(
            snapshot, expected_session_id="sesn_parent",
        )


@pytest.mark.parametrize("processed_at", [
    "yesterday",
    "2026-12-04T10:00:00",
    "2026-99-99T10:00:00Z",
])
def test_provider_orchestration_timestamp_must_be_valid_timezone_aware_iso8601(processed_at):
    snapshot = valid_snapshot()
    snapshot["processed_at"] = processed_at
    with pytest.raises(ValueError, match="timestamp"):
        validate_provider_orchestration_snapshot(
            snapshot, expected_session_id="sesn_parent",
        )


def test_provider_orchestration_accepts_timezone_aware_iso8601_timestamp():
    snapshot = valid_snapshot()
    snapshot["processed_at"] = "2026-12-04T10:00:00Z"
    assert validate_provider_orchestration_snapshot(
        snapshot, expected_session_id="sesn_parent",
    ) == snapshot


def test_provider_orchestration_accepts_valid_phase_event():
    snapshot = valid_snapshot()
    snapshot.update({
        "provider_event_type": "workflow_run.phase_started",
        "status": "phase_started",
        "workflow_run_id": "wrun_123",
        "phase_id": "phase_1",
    })
    assert validate_provider_orchestration_snapshot(
        snapshot, expected_session_id="sesn_parent",
    ) == snapshot


def test_provider_orchestration_accepts_terminal_workflow_result():
    snapshot = valid_snapshot()
    snapshot.update({
        "provider_event_type": "workflow_run.status_ended",
        "status": "ended",
        "workflow_run_id": "wrun_123",
        "workflow_result_type": "completed",
    })
    assert validate_provider_orchestration_snapshot(
        snapshot, expected_session_id="sesn_parent",
    ) == snapshot


def test_provider_orchestration_accepts_outcome_attribution_only_on_outcome_events():
    snapshot = valid_snapshot()
    snapshot.update({
        "provider_event_type": "span.outcome_evaluation_end",
        "status": "ended",
        "outcome_id": "outcome_123",
        "outcome_result": "satisfied",
        "outcome_iteration": 2,
    })
    assert validate_provider_orchestration_snapshot(
        snapshot, expected_session_id="sesn_parent",
    ) == snapshot


def test_provider_orchestration_rejects_phase_identity_on_non_phase_event():
    snapshot = valid_snapshot()
    snapshot["phase_id"] = "phase_1"
    with pytest.raises(ValueError, match="phase"):
        validate_provider_orchestration_snapshot(
            snapshot, expected_session_id="sesn_parent",
        )
