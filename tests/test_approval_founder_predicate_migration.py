"""Regression coverage for checking the founder who signed an approval."""

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory


MIGRATION = Path("migrations/versions/c3d5e7a9b1f2_approval_founder_verification.py")


def test_approval_founder_verifier_is_bound_to_stored_approval_and_active_actor():
    source = MIGRATION.read_text(encoding="utf-8")
    assert "SECURITY DEFINER" in source
    assert "SET search_path = pg_catalog, public" in source
    assert "public.approvals" in source
    assert "public.founder_authorities" in source
    assert "current_setting('agency_os.user_id', true)" in source
    assert "actor_membership" in source
    assert "approver_membership" in source
    assert "FROM PUBLIC, agency_os_worker" in source
    assert "TO agency_os_app" in source
    assert "p_approval_id" in source
    assert "p_user_id" not in source


def test_approval_founder_verifier_migration_follows_current_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    revision = script.get_revision("c3d5e7a9b1f2")
    assert revision.down_revision == "ab2d4f6a8c0e"
    assert script.get_heads() == ["e9b1d3f5a7c2"]
