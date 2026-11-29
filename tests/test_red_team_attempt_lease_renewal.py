"""Security contract for Red Team attempt lease renewal."""
from pathlib import Path
import importlib.util

import pytest


ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = (
    ROOT / "migrations" / "versions"
    / "v3c5e7a9b1d2_red_team_attempt_lease_renewal.py"
)


def test_renewal_requires_active_transaction_scoped_workspace_capability():
    source = MIGRATION_PATH.read_text()
    assert "session_user <> 'agency_os_worker'" in source
    assert "worker_workspace_transaction_context" in source
    assert "ctx.backend_pid = pg_backend_pid()" in source
    assert "ctx.transaction_id = txid_current()" in source
    assert "cap.invalidated_at IS NULL" in source
    assert "cap.expires_at > clock_timestamp()" in source
    assert "worker_has_workspace_context" in source


def test_renewal_checks_token_worker_scope_and_lease_generation():
    source = MIGRATION_PATH.read_text()
    assert "capability.token_hash = sha256(p_token)" in source
    assert "capability.org_id = active_context.org_id" in source
    assert "capability.workspace_id = active_context.workspace_id" in source
    assert "capability.worker_id = active_context.worker_id" in source
    assert "attempt_row.claimed_by = active_context.worker_id" in source
    assert "attempt_row.lease_generation = active_capability.lease_generation" in source
    assert "attempt_row.lease_expires_at > clock_timestamp()" in source


def test_renewal_is_capped_by_assessment_and_workspace_expiry():
    source = MIGRATION_PATH.read_text()
    assert "active_assessment.expires_at" in source
    assert "active_context.workspace_expires_at" in source
    assert "next_deadline := LEAST(" in source


def test_renewal_is_worker_only_and_downgrade_is_refused():
    spec = importlib.util.spec_from_file_location(
        "red_team_attempt_lease_renewal", MIGRATION_PATH,
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    assert migration.revision == "v3c5e7a9b1d2"
    assert migration.down_revision == "u2d4f6a8c0e1"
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
