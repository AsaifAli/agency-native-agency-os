"""Ensure default grants cannot make Red Team lifecycle history mutable."""
from pathlib import Path


MIGRATION = Path(
    "migrations/versions/f1a3c5e7b9d1_red_team_lifecycle_append_only_privileges.py"
)


def test_red_team_lifecycle_privilege_fix_revokes_app_mutation_grants():
    source = MIGRATION.read_text(encoding="utf-8")
    assert "REVOKE UPDATE, DELETE, TRUNCATE" in source
    assert "red_team_finding_remediations" in source
    assert "red_team_finding_verifications" in source
    assert "FROM agency_os_app" in source


def test_red_team_lifecycle_privilege_fix_does_not_restore_mutation_on_downgrade():
    source = MIGRATION.read_text(encoding="utf-8")
    assert "Unsafe downgrade refused" in source
