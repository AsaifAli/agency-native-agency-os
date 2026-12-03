from sqlalchemy import CheckConstraint, ForeignKeyConstraint

from app.red_team_models import RedTeamEvidenceObject


def test_red_team_evidence_index_is_workspace_and_attempt_scoped():
    table = RedTeamEvidenceObject.__table__
    assert table.name == "red_team_evidence_objects"
    assert {"org_id", "workspace_id", "assessment_id", "attempt_id"} <= set(table.columns.keys())
    assert {"artifact_id", "object_version_token", "sha256", "byte_size", "reference"} <= set(table.columns.keys())
    assert any(
        constraint.name == "uq_red_team_evidence_reference"
        for constraint in table.constraints
    )


def test_red_team_evidence_index_has_fail_closed_lifecycle_and_retention_metadata():
    table = RedTeamEvidenceObject.__table__
    status_check = next(
        constraint for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
        and constraint.name == "ck_red_team_evidence_status"
    )
    assert "verified" in str(status_check.sqltext)
    assert "deleted" in str(status_check.sqltext)
    assert table.columns["retention_until"].nullable is True
    assert table.columns["legal_hold"].nullable is False


def test_evidence_index_migration_backfills_canonical_refs_and_installs_completion_trigger():
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parents[1]
        / "migrations" / "versions"
        / "g8h0j2l4n6p8_red_team_evidence_index.py"
    ).read_text()
    assert "INSERT INTO public.red_team_evidence_objects" in migration
    assert "attempt.status IN ('passed', 'failed')" in migration
    assert "ON CONFLICT (org_id, workspace_id, reference) DO NOTHING" in migration
    assert "CREATE TRIGGER red_team_evidence_object_index" in migration
    assert "AFTER INSERT OR UPDATE OF evidence_references, status" in migration
    assert "SET row_security = off" in migration
    assert "OWNER TO agency_os_migrator" in migration



def test_evidence_reconciliation_worker_rpc_is_workspace_capability_scoped():
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parents[1]
        / "migrations" / "versions"
        / "j2k4m6n8p0q2_red_team_evidence_reconciliation.py"
    ).read_text()
    assert "list_red_team_evidence_reconciliation" in migration
    assert "record_red_team_evidence_reconciliation" in migration
    assert "worker_has_workspace_context" in migration
    assert "OWNER TO agency_os_migrator" in migration
    assert "GRANT EXECUTE" in migration
    assert "TO agency_os_worker" in migration
    assert "GRANT SELECT, UPDATE" not in migration
    assert "GRANT INSERT, UPDATE, DELETE" not in migration



def test_evidence_reconciliation_records_audit_and_never_grants_direct_table_writes():
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parents[1]
        / "migrations" / "versions"
        / "j2k4m6n8p0q2_red_team_evidence_reconciliation.py"
    ).read_text()
    assert "red_team.evidence.reconciled" in migration
    assert "INSERT INTO public.audit_events" in migration
    assert "REVOKE ALL ON FUNCTION" in migration
    assert "TO agency_os_worker" in migration
    assert "GRANT UPDATE ON TABLE public.red_team_evidence_objects" not in migration


def test_evidence_index_trigger_handles_status_only_terminal_transitions():
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parents[1]
        / "migrations" / "versions"
        / "i0j2l4n6p8q0_red_team_evidence_trigger_jsonb_guard.py"
    ).read_text()
    assert "OLD.evidence_references::jsonb IS NOT DISTINCT FROM NEW.evidence_references::jsonb" in migration
    assert "AND OLD.status = NEW.status THEN" in migration
    assert "ON CONFLICT (org_id, workspace_id, reference) DO NOTHING" in migration



def test_final_evidence_trigger_migration_preserves_jsonb_and_terminal_status_guard():
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parents[1]
        / "migrations" / "versions"
        / "k3l5m7n9p1r3_red_team_evidence_regex_bound.py"
    ).read_text()
    assert "OLD.evidence_references::jsonb IS NOT DISTINCT FROM NEW.evidence_references::jsonb" in migration
    assert "AND OLD.status = NEW.status THEN" in migration
    assert "ON CONFLICT (org_id, workspace_id, reference) DO NOTHING" in migration


def test_orphan_candidate_model_is_workspace_scoped_and_never_authorizes_deletion():
    from app.red_team_models import RedTeamEvidenceOrphanCandidate

    table = RedTeamEvidenceOrphanCandidate.__table__
    assert table.name == "red_team_evidence_orphan_candidates"
    assert {"org_id", "workspace_id", "artifact_id", "object_version_token"} <= set(table.columns.keys())
    assert {"first_seen_at", "last_seen_at", "observation_count", "status"} <= set(table.columns.keys())
    assert any(
        constraint.name == "uq_red_team_evidence_orphan_exact_version"
        for constraint in table.constraints
    )
    workspace_scope = next(
        constraint for constraint in table.constraints
        if isinstance(constraint, ForeignKeyConstraint)
        and constraint.name == "fk_red_team_evidence_orphan_workspace_scope"
    )
    assert list(workspace_scope.column_keys) == ["org_id", "workspace_id"]
    assert sum(
        1 for constraint in table.foreign_key_constraints
        if constraint.name == "fk_red_team_evidence_orphan_workspace_scope"
    ) == 1
    status_check = next(
        constraint for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
        and constraint.name == "ck_red_team_evidence_orphan_candidate_status"
    )
    assert "discovered" in str(status_check.sqltext)
    assert "manual_review" in str(status_check.sqltext)
    assert "deleted" not in str(status_check.sqltext)


def test_orphan_candidate_migration_is_tenant_isolated_and_non_mutable_by_app_or_worker():
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parents[1]
        / "migrations" / "versions"
        / "p6q8r0t2v4x6_red_team_evidence_orphan_candidates.py"
    ).read_text()
    assert 'down_revision = "d4f6a8c0e2b4"' in migration
    assert "uq_red_team_evidence_orphan_exact_version" in migration
    assert "ENABLE ROW LEVEL SECURITY" in migration
    assert "FORCE ROW LEVEL SECURITY" in migration
    assert "user_has_workspace_access" in migration
    assert "REVOKE ALL ON TABLE public.red_team_evidence_orphan_candidates" in migration
    assert "GRANT SELECT ON TABLE public.red_team_evidence_orphan_candidates" in migration
    assert "GRANT INSERT" not in migration
    assert "GRANT UPDATE" not in migration
    assert "GRANT DELETE" not in migration


def test_orphan_candidate_rpc_is_worker_capability_scoped_and_compares_exact_versions():
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parents[1]
        / "migrations" / "versions"
        / "q7r9s1u3w5y7_red_team_orphan_candidate_rpc.py"
    ).read_text()
    assert "record_red_team_evidence_orphan_candidate" in migration
    assert "session_user <> 'agency_os_worker'" in migration
    assert "worker_workspace_transaction_context" in migration
    assert "worker_has_workspace_context" in migration
    assert "evidence.artifact_id = p_artifact_id" in migration
    assert "evidence.object_version_token = encoded_version_token" in migration
    assert "encode(convert_to(p_object_version_token, 'UTF8'), 'base64')" in migration
    assert "ON CONFLICT" in migration
    assert "observation_count" in migration
    assert "red_team.evidence.orphan_candidate.observed" in migration
    assert "REVOKE ALL ON FUNCTION" in migration
    assert "GRANT EXECUTE ON FUNCTION" in migration
    assert "TO agency_os_worker" in migration
    assert "GRANT INSERT" not in migration
    assert "GRANT DELETE" not in migration


def test_inventory_scan_model_persists_workspace_scoped_continuation_and_completion():
    from app.red_team_models import RedTeamEvidenceInventoryScan

    table = RedTeamEvidenceInventoryScan.__table__
    assert table.name == "red_team_evidence_inventory_scans"
    assert {"org_id", "workspace_id", "key_marker", "version_marker", "next_offset"} <= set(table.columns.keys())
    assert {"status", "page_count", "version_count", "completed_at"} <= set(table.columns.keys())
    assert any(
        constraint.name == "uq_red_team_evidence_inventory_scan_workspace"
        for constraint in table.constraints
    )
    status_check = next(
        constraint for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
        and constraint.name == "ck_red_team_evidence_inventory_scan_status"
    )
    assert "complete" in str(status_check.sqltext)
    from app.db import REQUIRED_RLS_TABLES
    assert "red_team_evidence_inventory_scans" in REQUIRED_RLS_TABLES


def test_inventory_scan_migration_is_workspace_scoped_and_worker_mutation_is_rpc_only():
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parents[1]
        / "migrations" / "versions"
        / "r8s0t2v4x6z8_red_team_inventory_scan_state.py"
    ).read_text()
    assert 'down_revision = "q7r9s1u3w5y7"' in migration
    assert "uq_red_team_evidence_inventory_scan_workspace" in migration
    assert "key_marker" in migration and "version_marker" in migration
    assert "FORCE ROW LEVEL SECURITY" in migration
    assert "user_has_workspace_access" in migration
    assert "REVOKE ALL ON TABLE public.red_team_evidence_inventory_scans" in migration
    assert "GRANT SELECT ON TABLE public.red_team_evidence_inventory_scans" in migration
    assert "GRANT INSERT" not in migration
    assert "GRANT UPDATE" not in migration
    assert "GRANT DELETE" not in migration


def test_orphan_and_inventory_records_restrict_workspace_deletion():
    from app.red_team_models import (
        RedTeamEvidenceOrphanCandidate,
        RedTeamEvidenceInventoryScan,
    )

    for model in (RedTeamEvidenceOrphanCandidate, RedTeamEvidenceInventoryScan):
        constraint = next(
            item for item in model.__table__.foreign_key_constraints
            if item.name and item.name.endswith("workspace_scope")
        )
        assert constraint.ondelete == "RESTRICT"

def test_orphan_candidate_workspace_foreign_key_is_created_and_verified():
    from pathlib import Path

    versions = Path(__file__).resolve().parents[1] / "migrations" / "versions"
    creation = (
        versions / "p6q8r0t2v4x6_red_team_evidence_orphan_candidates.py"
    ).read_text()
    guard = (
        versions / "q8s0u2w4y6a8_red_team_orphan_candidate_capability_rpc.py"
    ).read_text()

    assert 'down_revision = "d4f6a8c0e2b4"' in creation
    assert "fk_red_team_evidence_orphan_workspace_scope" in creation
    assert '["org_id", "workspace_id"]' in creation
    assert '["workspaces.org_id", "workspaces.id"]' in creation

    assert 'down_revision = "r8s0t2v4x6z8"' in guard
    assert "fk_red_team_evidence_orphan_workspace_scope" in guard
    assert "orphan candidate workspace scope constraint is missing" in guard

def test_inventory_cursor_rpcs_require_worker_capability_and_advance_atomically():
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parents[1]
        / "migrations" / "versions"
        / "s9t1v3x5z7b9_red_team_inventory_scan_rpcs.py"
    ).read_text()
    assert 'down_revision = "q8s0u2w4y6a8"' in migration
    assert "load_red_team_evidence_inventory_scan" in migration
    assert "advance_red_team_evidence_inventory_scan" in migration
    assert "session_user <> 'agency_os_worker'" in migration
    assert "worker_workspace_transaction_context" in migration
    assert "worker_has_workspace_context" in migration
    assert "FOR UPDATE" in migration
    assert "p_expected_key_marker" in migration
    assert "p_expected_version_marker" in migration
    assert "scan.next_offset" in migration
    assert "scan.offset" not in migration
    assert "red_team.evidence.inventory_page_committed" in migration
    assert "REVOKE ALL ON FUNCTION" in migration
    assert "GRANT EXECUTE ON FUNCTION" in migration
    assert "TO agency_os_worker" in migration
    assert "GRANT INSERT" not in migration
    assert "GRANT UPDATE" not in migration
    assert "GRANT DELETE" not in migration


def test_inventory_cursor_load_rpc_casts_varchar_columns_to_declared_text_types():
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parents[1]
        / "migrations" / "versions"
        / "t1u3w5y7a9c1_red_team_inventory_cursor_type_fix.py"
    ).read_text()
    assert 'revision = "t1u3w5y7a9c1"' in migration
    assert 'down_revision = "s9t1v3x5z7b9"' in migration
    assert "scan.key_marker::text" in migration
    assert "scan.version_marker::text" in migration
    assert "scan.status::text" in migration


def test_inventory_scan_restarts_completed_workspace_scan_after_24_hours():
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parents[1]
        / "migrations" / "versions"
        / "t3v5x7z9b1d3_red_team_inventory_scan_recurrence.py"
    ).read_text()
    assert 'revision = "t3v5x7z9b1d3"' in migration
    assert 'down_revision = "t2u4v6x8z0a2"' in migration
    assert "interval '24 hours'" in migration
    assert "red_team.evidence.inventory_scan.restarted" in migration
    assert "status = 'ready'" in migration
