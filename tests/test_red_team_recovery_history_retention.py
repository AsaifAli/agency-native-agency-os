"""Recovery history must survive deletion of the business records it describes."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = (
    ROOT / "migrations" / "versions"
    / "z1a3c5e7f9b2_preserve_red_team_recovery_history.py"
)


def test_recovery_history_migration_validates_and_removes_exact_business_foreign_keys():
    source = MIGRATION.read_text()
    assert 'revision = "z1a3c5e7f9b2"' in source
    assert 'down_revision = "c3d5e7a9b1f2"' in source
    assert "pg_catalog.pg_constraint" in source
    assert "pg_catalog.pg_attribute" in source
    assert "constraint_row.conkey" in source
    assert "constraint_row.contype = 'f'" in source
    assert "constraint_row.confdeltype" in source
    assert "public.red_team_assessments" in source
    assert "public.red_team_scenario_attempts" in source
    assert "assessment_id" in source
    assert "attempt_id" in source
    assert "next_attempt_id" in source
    assert 'type_="foreignkey"' in source
    assert "refusing to alter an unrecognized schema" in source
    assert "refusing to remove an unrecognized constraint" in source
    assert "ON DELETE CASCADE" not in source


def test_recovery_history_retains_tenant_and_business_identifiers_without_foreign_keys():
    original = (
        ROOT / "migrations" / "versions"
        / "w5d7f9a1c3e4_red_team_expired_attempt_recovery.py"
    ).read_text()
    follow_up = MIGRATION.read_text()

    assert "org_id varchar(36) NOT NULL" in original
    assert "workspace_id varchar(36) NOT NULL" in original
    assert "assessment_id varchar(36) NOT NULL" in original
    assert "attempt_id varchar(36) NOT NULL" in original
    assert "next_attempt_id varchar(36)" in original
    assert "op.drop_constraint(" in follow_up
    assert "DROP TABLE" not in follow_up
