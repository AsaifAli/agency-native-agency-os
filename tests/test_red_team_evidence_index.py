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
