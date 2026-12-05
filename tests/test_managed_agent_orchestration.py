import pytest

from app.managed_agent_orchestration import validate_multiagent_config


def reference(index):
    return {
        "agent_id": f"00000000-0000-4000-8000-{index:012d}",
        "version_id": f"10000000-0000-4000-8000-{index:012d}",
    }


def test_multiagent_config_pins_separate_subagent_and_workflow_rosters():
    value = validate_multiagent_config({
        "subagents": [reference(1)],
        "workflows": [reference(2)],
        "advisor_model": "claude-opus-5-5",
    })
    assert value["subagents"] == [reference(1)]
    assert value["workflows"] == [reference(2)]
    assert value["advisor_model"] == "claude-opus-5-5"


def test_multiagent_config_rejects_duplicate_reference_across_groups():
    with pytest.raises(ValueError, match="references must be unique"):
        validate_multiagent_config({
            "subagents": [reference(1)],
            "workflows": [reference(1)],
        })


def test_multiagent_config_rejects_combined_roster_over_twenty():
    with pytest.raises(ValueError, match="combined specialist roster"):
        validate_multiagent_config({
            "subagents": [reference(i) for i in range(1, 11)],
            "workflows": [reference(i) for i in range(11, 22)],
        })


def test_multiagent_config_rejects_unknown_fields_and_unpinned_agents():
    with pytest.raises(ValueError, match="only subagents"):
        validate_multiagent_config({"subagents": [], "inline_agents": True})
    with pytest.raises(ValueError, match="pin an OS Agent"):
        validate_multiagent_config({"subagents": [{"agent_id": reference(1)["agent_id"]}]})


def test_multiagent_config_requires_a_specialist_or_advisor():
    with pytest.raises(ValueError, match="at least one"):
        validate_multiagent_config({"subagents": [], "workflows": []})


def _thread_snapshot(event_type="session.thread_status_running", status="running"):
    return {
        "provider_event_id": "evt_thread_001",
        "provider_session_id": "sesn_parent_001",
        "provider_event_type": event_type,
        "status": status,
        "session_thread_id": "thread_child_001",
        "workflow_run_id": None,
        "agent_name": "Research specialist",
        "phase_id": None,
        "workflow_result_type": None,
        "outcome_id": None,
        "outcome_result": None,
        "outcome_iteration": None,
        "processed_at": "2026-12-05T10:00:00+00:00",
        "os_agent_id": None,
        "os_agent_version_id": None,
    }


def test_provider_child_execution_snapshot_persists_tenant_scoped_thread_event():
    from app.managed_agent_orchestration import persist_provider_child_execution_snapshot

    class FakeDB:
        def __init__(self):
            self.calls = []

        def execute(self, statement, params):
            self.calls.append((str(statement), params))

    db = FakeDB()
    persisted = persist_provider_child_execution_snapshot(
        db,
        org_id="00000000-0000-4000-8000-000000000001",
        workspace_id="00000000-0000-4000-8000-000000000002",
        execution_id="00000000-0000-4000-8000-000000000003",
        snapshot=_thread_snapshot(),
    )

    assert persisted is True
    sql, params = db.calls[0]
    assert "INSERT INTO provider_child_executions" in sql
    assert "ON CONFLICT (org_id, workspace_id, parent_execution_id, provider_thread_id)" in sql
    assert "provider_child_executions.status = 'terminated'" in sql
    assert params["status"] == "running"
    assert params["provider_thread_id"] == "thread_child_001"
    assert params["provider_session_id"] == "sesn_parent_001"


def test_provider_child_execution_snapshot_rejects_stale_created_transition_after_start():
    from app.managed_agent_orchestration import persist_provider_child_execution_snapshot

    class FakeDB:
        def execute(self, statement, params):
            self.statement = str(statement)
            self.params = params

    db = FakeDB()
    snapshot = _thread_snapshot(
        event_type="session.thread_created",
        status="created",
    )
    assert persist_provider_child_execution_snapshot(
        db, org_id="org-1", workspace_id="workspace-1",
        execution_id="execution-1", snapshot=snapshot,
    )
    # The upsert must not let a delayed created event roll a running/idle
    # child backwards, and must keep the last accepted event attribution.
    assert "provider_child_executions.status IN ('running', 'idle', 'rescheduled')" in db.statement
    assert "EXCLUDED.status = 'created'" in db.statement
    assert "THEN provider_child_executions.last_provider_event_id" in db.statement
    assert db.params["status"] == "created"


def test_provider_child_execution_snapshot_does_not_resurrect_terminated_thread():
    from app.managed_agent_orchestration import persist_provider_child_execution_snapshot

    class FakeDB:
        def __init__(self):
            self.statement = ""

        def execute(self, statement, params):
            self.statement = str(statement)
            self.params = params

    db = FakeDB()
    assert persist_provider_child_execution_snapshot(
        db,
        org_id="org-1",
        workspace_id="workspace-1",
        execution_id="execution-1",
        snapshot=_thread_snapshot(),
    )
    assert "WHEN provider_child_executions.status = 'terminated'" in db.statement
    assert "THEN 'terminated'" in db.statement


def test_provider_child_execution_snapshot_ignores_non_thread_events():
    from app.managed_agent_orchestration import persist_provider_child_execution_snapshot

    class FakeDB:
        def execute(self, *_args, **_kwargs):
            raise AssertionError("non-thread events must not create child execution rows")

    snapshot = _thread_snapshot("workflow_run.status_running", "running")
    snapshot["session_thread_id"] = None
    snapshot["workflow_run_id"] = "workflow_001"
    assert persist_provider_child_execution_snapshot(
        FakeDB(), org_id="org-1", workspace_id="workspace-1",
        execution_id="execution-1", snapshot=snapshot,
    ) is False


def test_provider_child_execution_snapshot_rejects_non_object_input():
    from app.managed_agent_orchestration import persist_provider_child_execution_snapshot

    with pytest.raises(ValueError, match="must be an object"):
        persist_provider_child_execution_snapshot(
            object(), org_id="org-1", workspace_id="workspace-1",
            execution_id="execution-1", snapshot=None,
        )
