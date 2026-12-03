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
    assert "outbox_row.attempts = p_attempt" in sql
    assert "outbox_row.lease_expires_at > clock_timestamp()" in sql
    assert "outbox_row.status = 'processing'" in sql
    assert "FOR UPDATE OF outbox_row" in sql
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
