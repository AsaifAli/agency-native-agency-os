"""Worker artifact retention is constrained to its live workspace capability."""
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory


MIGRATION = Path("migrations/versions/td20261206g7_artifact_retention_worker_scope.py")


def test_artifact_retention_worker_migration_extends_the_single_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    revision = script.get_revision("td20261206g7")
    assert revision.down_revision == "td20261206f6"
    assert script.get_heads() == ["td20261206g7"]


def test_artifact_retention_uses_capability_bound_definer_rpc_without_worker_table_grants():
    source = MIGRATION.read_text(encoding="utf-8")
    assert "purge_expired_artifact_extracted_content" in source
    assert "SECURITY DEFINER" in source
    assert "session_user <> 'agency_os_worker'" in source
    assert "worker_workspace_transaction_context" in source
    assert "worker_has_workspace_context(ctx.org_id, ctx.workspace_id)" in source
    assert "scope_count <> 1" in source
    assert "FOR UPDATE SKIP LOCKED" in source
    assert "GRANT EXECUTE ON FUNCTION" in source
    assert "GRANT SELECT ON TABLE public.artifacts" not in source
    assert "GRANT UPDATE" not in source
    assert "GRANT DELETE" not in source
