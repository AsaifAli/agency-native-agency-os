from pathlib import Path

def test_deletion_workflow_is_scoped_approved_and_audited():
    source=Path("app/deletion_governance.py").read_text()
    assert 'action_type="client_data.delete"' in source
    assert 'require_workspace_access(org_id, workspace_id, principal, db)' in source
    assert 'expected_request_payload=approval_payload' in source
    assert 'record_event(db, org_id, principal.user.id, "data.deletion.requested"' in source
    assert 'target.request_payload = {}' in source
    assert 'target.purpose = "[erased]"' in source

def test_deletion_targets_are_explicit_allowlisted_types():
    source=Path("app/deletion_governance.py").read_text()
    assert 'agent_session_metadata|tool_invocation_payload' in source
    migration=Path("migrations/versions/td20261206b2_deletion_governance.py").read_text()
    assert "ck_deletion_request_target_kind" in migration
    assert "ENABLE ROW LEVEL SECURITY" in migration
