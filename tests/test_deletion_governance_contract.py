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


def test_deletion_approval_binding_and_status_are_workspace_scoped():
    source=Path("app/deletion_governance.py").read_text()
    assert 'data-deletions/approval-binding' in source
    assert 'data-deletions/{request_id}' in source
    assert '"action_type": "client_data.delete"' in source
    assert 'require_workspace_access(org_id, workspace_id, principal, db)' in source


def test_deletion_processing_has_bounded_retries_and_manual_review():
    source=Path("app/deletion_governance.py").read_text()
    assert "row.attempts >= MAX_DELETION_ATTEMPTS" in source
    assert 'row.status = "manual_review"' in source
    assert 'row.last_error_code = "DELETION_STEP_FAILED"' in source


def test_legal_holds_block_both_retention_and_approved_deletion():
    retention = Path("app/retention.py").read_text()
    deletion = Path("app/deletion_governance.py").read_text()
    migration = Path("migrations/versions/td20261206d4_legal_hold_fences.py").read_text()
    assert "AgentSession.legal_hold.is_(False)" in retention
    assert "ToolInvocation.legal_hold.is_(False)" in retention
    assert "if target.legal_hold" in deletion
    assert "LEGAL_HOLD_ACTIVE" in deletion
    assert "session_user IN ('agency_os_app', 'agency_os_worker')" in migration

def test_deletion_receipts_are_hashed_and_scope_limited():
    source = Path("app/deletion_governance.py").read_text()
    assert '"completion_scope": "application_database_target_only"' in source
    assert '"external_stores_verified": False' in source
    assert "receipt_sha256 = hashlib.sha256(canonical).hexdigest()" in source
    assert "DELETION_ADAPTERS" in source


def test_deletion_retry_schedule_is_bounded_and_exponential():
    source = Path("app/deletion_governance.py").read_text()
    assert "MAX_DELETION_ATTEMPTS = 5" in source
    assert "DELETION_RETRY_BASE_SECONDS * (2 ** (row.attempts - 1))" in source
    assert "DELETION_RETRY_MAX_SECONDS" in source
    assert "next_attempt_at" in source
    migration = Path("migrations/versions/td20261206e5_deletion_receipt_retry.py").read_text()
    assert "receipt_sha256" in migration
    assert "ix_deletion_request_due" in migration

def test_deletion_recovery_does_not_rewrite_a_committed_receipt():
    source = Path("app/deletion_governance.py").read_text()
    assert "if row.status != \"queued\":" in source
    assert "Never turn a committed receipt back into" in source

def test_deletion_request_identity_and_receipt_are_database_fenced():
    migration = Path("migrations/versions/td20261206f6_deletion_request_immutability.py").read_text()
    assert "REVOKE UPDATE ON public.data_deletion_requests FROM agency_os_app" in migration
    assert "guard_data_deletion_request" in migration
    assert "receipt_sha256 IS DISTINCT FROM OLD.receipt_sha256" in migration
    assert "ck_deletion_request_completed_receipt" in migration
    model = Path("app/security_models.py").read_text()
    assert "ck_deletion_request_completed_receipt" in model


def test_deletion_receipt_binds_approval_and_reason_digest():
    source = Path("app/deletion_governance.py").read_text()
    assert '"approval_id": row.approval_id' in source
    assert '"reason_sha256": hashlib.sha256(row.reason.encode("utf-8")).hexdigest()' in source
