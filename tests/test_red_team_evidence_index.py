from sqlalchemy import CheckConstraint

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


def test_evidence_index_has_recoverable_reconciliation_lease_metadata():
    table = RedTeamEvidenceObject.__table__
    assert {"reconcile_lease_owner", "reconcile_lease_expires_at", "reconcile_attempts"} <= set(table.columns.keys())
    assert any(
        constraint.name == "ck_red_team_evidence_reconcile_attempts"
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_red_team_evidence_reconcile_lease"
        for index in table.indexes
    )


def test_evidence_reconciliation_rpc_claims_and_fences_expiring_rows():
    from pathlib import Path

    migration = (
        Path(__file__).resolve().parents[1]
        / "migrations" / "versions"
        / "j2k4m6n8p0q2_red_team_evidence_reconciliation.py"
    ).read_text()
    assert "status = 'reconciling'" in migration
    assert "reconcile_lease_owner = active_scope.worker_id" in migration
    assert "reconcile_lease_expires_at <= clock_timestamp()" in migration
    assert "FOR UPDATE SKIP LOCKED" in migration
    assert "reconcile_attempts = evidence.reconcile_attempts + 1" in migration
    assert "evidence.reconcile_lease_owner = active_scope.worker_id" in migration
    assert "evidence.reconcile_lease_expires_at > clock_timestamp()" in migration
