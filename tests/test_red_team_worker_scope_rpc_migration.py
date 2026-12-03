from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory


MIGRATION = Path(
    "migrations/versions/n7p9r1t3v5x7_red_team_worker_scope_read_rpc.py"
)


def test_worker_scope_rpc_is_bound_to_live_workspace_and_attempt_capabilities():
    source = MIGRATION.read_text(encoding="utf-8")
    assert "SECURITY DEFINER" in source
    assert "SET search_path = pg_catalog, public, agency_os_private" in source
    assert "session_user <> 'agency_os_worker'" in source
    assert "worker_workspace_transaction_context" in source
    assert "worker_has_workspace_context" in source
    assert "capability.token_hash = sha256(p_token)" in source
    assert "attempt_row.lease_generation = active_capability.lease_generation" in source
    assert "attempt_row.lease_expires_at > clock_timestamp()" in source
    assert "assessment_row.environment IN ('local', 'development', 'staging')" in source
    assert "assessment_row.data_class IN ('public', 'synthetic')" in source
    assert "scenario_ids::jsonb" in source
    assert "FROM PUBLIC, agency_os_app" in source
    assert "TO agency_os_worker" in source
    assert "GRANT SELECT" not in source


def test_worker_scope_rpc_is_merged_into_the_single_migration_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    revision = script.get_revision("n7p9r1t3v5x7")

    assert revision.down_revision == "m5n7p9q1r3t5"
    assert "n7p9r1t3v5x7" in script.get_revision("c3e7a9b1d5f2").down_revision
    assert script.get_heads() == ["f2a4c6e8b0d1"]
