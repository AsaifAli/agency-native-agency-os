"""Security contract for transaction-scoped Red Team worker claims."""
from pathlib import Path
import importlib.util

import pytest


ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = (
    ROOT / "migrations" / "versions"
    / "u2d4f6a8c0e1_red_team_worker_scope_binding.py"
)


def test_claim_derives_workspace_and_worker_from_live_database_context():
    source = MIGRATION_PATH.read_text()
    assert "worker_workspace_transaction_context" in source
    assert "worker_workspace_capabilities" in source
    assert "ctx.backend_pid = pg_backend_pid()" in source
    assert "ctx.transaction_id = txid_current()" in source
    assert "cap.invalidated_at IS NULL" in source
    assert "cap.expires_at > clock_timestamp()" in source
    assert "cap.worker_id = ctx.worker_id" in source
    assert "cap.org_id = ctx.org_id" in source
    assert "cap.workspace_id = ctx.workspace_id" in source
    assert "ctx.worker_id = p_worker_id" in source
    assert "worker_has_workspace_context" in source
    assert "active_context.org_id" in source
    assert "active_context.workspace_id" in source
    assert "claimed_by = active_context.worker_id" in source


def test_claim_has_no_global_workspace_fallback_and_caps_lease_to_assessment():
    source = MIGRATION_PATH.read_text()
    assert "WHERE attempt_row.org_id = active_context.org_id" in source
    assert "AND attempt_row.workspace_id = active_context.workspace_id" in source
    assert "LEAST(" in source
    assert "selected_assessment.expires_at" in source
    assert "RAISE EXCEPTION 'active workspace maintenance capability required'" in source


def test_scope_binding_migration_is_worker_only_and_refuses_unsafe_downgrade():
    spec = importlib.util.spec_from_file_location(
        "red_team_worker_scope_binding", MIGRATION_PATH,
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    assert migration.revision == "u2d4f6a8c0e1"
    assert migration.down_revision == "t1c3e5a7b9d2"
    source = MIGRATION_PATH.read_text()
    assert "SECURITY DEFINER" in source
    assert "session_user <> 'agency_os_worker'" in source
    assert "TO agency_os_worker" in source
    assert "FROM PUBLIC, agency_os_app" in source

    class Dialect:
        name = "postgresql"

    class Bind:
        dialect = Dialect()

    class Operations:
        @staticmethod
        def get_bind():
            return Bind()

    migration.op = Operations
    with pytest.raises(RuntimeError, match="Unsafe downgrade refused"):
        migration.downgrade()
