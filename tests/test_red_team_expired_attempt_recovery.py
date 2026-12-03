"""Security and retry contract for Red Team expired-lease recovery."""
from pathlib import Path
import importlib.util

import pytest


ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = (
    ROOT / "migrations" / "versions"
    / "w5d7f9a1c3e4_red_team_expired_attempt_recovery.py"
)


def test_recovery_is_scoped_to_live_workspace_transaction_and_worker_role():
    source = MIGRATION_PATH.read_text()
    assert "session_user <> 'agency_os_worker'" in source
    assert "worker_workspace_transaction_context" in source
    assert "ctx.backend_pid = pg_backend_pid()" in source
    assert "ctx.transaction_id = txid_current()" in source
    assert "worker_has_workspace_context" in source
    assert "attempt_row.org_id = active_context.org_id" in source
    assert "attempt_row.workspace_id = active_context.workspace_id" in source


def test_recovery_invalidates_old_capability_and_preserves_attempt_history():
    source = MIGRATION_PATH.read_text()
    assert "capability.invalidated_at IS NULL" in source
    assert "SET invalidated_at = clock_timestamp()" in source
    assert "SET status = 'abandoned'" in source
    assert "error_code = 'WORKER_LEASE_EXPIRED'" in source
    assert "attempt_row.lease_generation" in source


def test_recovery_retries_are_bounded_and_idempotent():
    source = MIGRATION_PATH.read_text()
    assert "p_batch_size NOT BETWEEN 1 AND 100" in source
    assert "expired_row.attempt_number < 3" in source
    assert "expired_row.attempt_number + 1" in source
    assert "ON CONFLICT (" in source
    assert "status = 'queued'" in source
    assert "LIMIT p_batch_size" in source
    assert "SKIP LOCKED" in source


def test_recovery_writes_durable_private_history_and_finalizes_exhausted_assessments():
    source = MIGRATION_PATH.read_text()
    assert "red_team_worker_recovery_events" in source
    assert "REVOKE ALL ON TABLE" in source
    assert "FROM PUBLIC, agency_os_app, agency_os_worker" in source
    assert "INSERT INTO agency_os_private.red_team_worker_recovery_events" in source
    assert "SET status = 'incomplete'" in source
    assert "NOT EXISTS (" in source


def test_recovery_migration_is_worker_only_and_downgrade_is_refused():
    spec = importlib.util.spec_from_file_location(
        "red_team_expired_attempt_recovery", MIGRATION_PATH,
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    assert migration.revision == "w5d7f9a1c3e4"
    assert migration.down_revision == "v4c6e8a0b2d3"
    source = MIGRATION_PATH.read_text()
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
