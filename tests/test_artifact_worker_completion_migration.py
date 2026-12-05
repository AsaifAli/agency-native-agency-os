from pathlib import Path


def test_artifact_worker_completion_migration_binds_updates_to_exact_live_lease():
    path = Path(
        "migrations/versions/n9b1d3f5a7c9_artifact_worker_completion_capabilities.py"
    )
    sql = path.read_text(encoding="utf-8")
    compile(sql, str(path), "exec")

    assert 'revision = "n9b1d3f5a7c9"' in sql
    assert 'down_revision = "m8n0p2r4t6v8"' in sql
    assert "complete_artifact_scan" in sql
    assert "complete_artifact_delete" in sql
    assert "session_user <> 'agency_os_worker'" in sql
    assert "worker_has_workspace_context" in sql
    assert "event_row.attempts = p_attempt" in sql
    assert "event_row.lease_expires_at > clock_timestamp()" in sql
    assert "event_row.status = 'processing'" in sql
    assert "FOR UPDATE OF event_row" in sql
    assert "UPDATE public.outbox_events" in sql
    assert "status = 'published'" in sql
    assert "published_at = clock_timestamp()" in sql
    assert "artifact.object_version IS DISTINCT FROM p_object_version" in sql
    assert "artifact.sha256 IS DISTINCT FROM p_sha256" in sql
    assert "artifact.byte_size IS DISTINCT FROM p_byte_size" in sql
    assert "REVOKE ALL ON FUNCTION" in sql
    assert "TO agency_os_worker" in sql
    assert "FROM PUBLIC, agency_os_app" in sql
    assert "guard_artifact_delete_fence" in sql
    assert "NEW.status IN ('deleting', 'deleted')" in sql
    assert "NEW.object_version IS DISTINCT FROM OLD.object_version" in sql
    assert "NEW.legal_hold IS TRUE" in sql


def test_artifact_worker_completion_migration_is_forward_only():
    path = Path(
        "migrations/versions/n9b1d3f5a7c9_artifact_worker_completion_capabilities.py"
    )
    sql = path.read_text(encoding="utf-8")
    assert "Unsafe downgrade refused" in sql


def test_artifact_content_inspection_migration_is_tenant_bound_and_lease_fenced():
    path = Path("migrations/versions/td20261205c3_artifact_content_inspection.py")
    sql = path.read_text(encoding="utf-8")
    compile(sql, str(path), "exec")
    assert 'revision = "td20261205c3"' in sql
    assert 'down_revision = "td20261205b2"' in sql
    assert "complete_artifact_scan_with_inspection" in sql
    assert "SECURITY DEFINER" in sql
    assert "session_user <> 'agency_os_worker'" in sql
    assert "complete_artifact_scan(" in sql
    assert "worker_workspace_transaction_context" in sql
    assert "worker_has_workspace_context" in sql
    assert "delivery.aggregate_id = p_artifact_id" in sql
    assert "delivery.status = 'published'" in sql
    assert "p_redaction_counts::json" in sql
    assert "GRANT EXECUTE" in sql
    assert "TO agency_os_worker" in sql
    assert "FROM PUBLIC, agency_os_app" in sql


def test_artifact_delete_completion_erases_extracted_text_and_restricts_app_mutation():
    path = Path("migrations/versions/td20261205d4_artifact_content_delete_cleanup.py")
    sql = path.read_text(encoding="utf-8")
    compile(sql, str(path), "exec")
    assert 'revision = "td20261205d4"' in sql
    assert 'down_revision = "td20261205c3"' in sql
    assert "complete_artifact_delete_with_content_cleanup" in sql
    assert "complete_artifact_delete(" in sql
    assert "content_inspection_status = 'erased'" in sql
    assert "extracted_text = NULL" in sql
    assert "extracted_text_sha256 = NULL" in sql
    assert "session_user = 'agency_os_app'" in sql
    assert "BEFORE INSERT OR UPDATE ON public.artifacts" in sql
    assert "NEW.content_redaction_counts::jsonb IS DISTINCT FROM '{}'::jsonb" in sql
    assert "NEW.content_redaction_counts::jsonb IS DISTINCT FROM OLD.content_redaction_counts::jsonb" in sql
    assert "SECURITY DEFINER" in sql
    assert "worker_has_workspace_context" in sql
    assert "GRANT EXECUTE" in sql
    assert "TO agency_os_worker" in sql
