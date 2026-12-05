from app.managed_agent_orchestration import persist_provider_child_execution_snapshot


class CaptureDB:
    def __init__(self):
        self.calls = []

    def execute(self, statement, params):
        self.calls.append((str(statement), params))


def snapshot(event_type="session.thread_created", status="created"):
    return {
        "provider_event_id": "sevt_child_created",
        "provider_session_id": "sesn_parent",
        "provider_event_type": event_type,
        "status": status,
        "session_thread_id": "sthr_child_1",
        "workflow_run_id": None,
        "agent_name": "Research Specialist",
        "phase_id": None,
        "workflow_result_type": None,
        "outcome_id": None,
        "outcome_result": None,
        "outcome_iteration": None,
        "processed_at": "2026-12-05T10:00:00+00:00",
        "os_agent_id": "12345678-1234-1234-1234-123456789012",
        "os_agent_version_id": "22345678-1234-1234-1234-123456789012",
    }


def test_child_thread_lifecycle_is_persisted_as_scoped_child_execution():
    db = CaptureDB()
    result = persist_provider_child_execution_snapshot(
        db,
        org_id="org-1",
        workspace_id="workspace-1",
        execution_id="execution-1",
        snapshot=snapshot(),
    )
    assert result is True
    assert len(db.calls) == 1
    sql, params = db.calls[0]
    assert "INSERT INTO provider_child_executions" in sql
    assert "ON CONFLICT (org_id, workspace_id, parent_execution_id, provider_thread_id)" in sql
    assert params["org_id"] == "org-1"
    assert params["workspace_id"] == "workspace-1"
    assert params["parent_execution_id"] == "execution-1"
    assert params["provider_session_id"] == "sesn_parent"
    assert params["provider_thread_id"] == "sthr_child_1"
    assert params["os_agent_id"] == "12345678-1234-1234-1234-123456789012"
    assert params["status"] == "created"


def test_child_thread_status_transition_updates_lifecycle_state():
    db = CaptureDB()
    event = snapshot("session.thread_status_terminated", "terminated")
    assert persist_provider_child_execution_snapshot(
        db, org_id="org-1", workspace_id="workspace-1",
        execution_id="execution-1", snapshot=event,
    ) is True
    sql, params = db.calls[0]
    assert "finished_at = CASE" in sql
    assert params["status"] == "terminated"


def test_child_thread_messages_are_not_persisted_as_lifecycle_transitions():
    db = CaptureDB()
    event = snapshot("agent.thread_message_received", "message_received")
    assert persist_provider_child_execution_snapshot(
        db, org_id="org-1", workspace_id="workspace-1",
        execution_id="execution-1", snapshot=event,
    ) is False
    assert db.calls == []


def test_child_thread_snapshot_rejects_mismatched_agent_version_identity():
    db = CaptureDB()
    event = snapshot()
    event["os_agent_version_id"] = None
    import pytest
    with pytest.raises(ValueError, match="agent identity"):
        persist_provider_child_execution_snapshot(
            db, org_id="org-1", workspace_id="workspace-1",
            execution_id="execution-1", snapshot=event,
        )
