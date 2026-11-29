"""Security contract for the artifact worker's narrow database capability."""

from pathlib import Path
import importlib.util

import pytest


ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "migrations" / "versions"
MIGRATION_PATH = MIGRATIONS / "b0c1d2e3f4a5_artifact_worker_operation_capability.py"


def test_artifact_worker_capability_is_a_narrow_security_definer_rpc():
    spec = importlib.util.spec_from_file_location(
        "artifact_worker_operation_capability", MIGRATION_PATH,
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    assert migration.revision == "b0c1d2e3f4a5"
    assert migration.down_revision == "a4d5e6f7a8b9"
    source = MIGRATION_PATH.read_text()
    assert "SECURITY DEFINER" in source
    assert "session_user <> 'agency_os_worker'" in source
    assert "worker_workspace_transaction_context" in source
    assert "worker_workspace_capabilities" in source
    assert "worker_has_workspace_context" in source
    assert "public.outbox_events" in source
    assert "claimed_by" in source
    assert "lease_expires_at > clock_timestamp()" in source
    assert "attempts = p_attempt" in source
    assert "artifact_version" in source
    assert "FOR SHARE" in source
    assert "ALTER FUNCTION agency_os_private.read_artifact_operation_context" in source
    assert "TO agency_os_worker" in source
    assert "FROM PUBLIC, agency_os_app" in source


def test_artifact_worker_rpc_does_not_grant_direct_artifact_table_access():
    source = MIGRATION_PATH.read_text()
    assert "GRANT SELECT ON TABLE public.artifacts TO agency_os_worker" not in source
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON public.artifacts TO agency_os_worker" not in source
    assert "original_filename" not in source
    assert "RETURNS TABLE" in source


def test_artifact_worker_rpc_fences_each_operation_to_its_expected_state():
    source = MIGRATION_PATH.read_text()
    assert "artifact.store.requested" in source
    assert "artifact.scan.requested" in source
    assert "artifact.delete.requested" in source
    assert "initiated" in source
    assert "scanning" in source
    assert "deleting" in source
    assert "legal_hold" in source
    assert "object_version" in source
    assert "scanner_sha256" in source
    assert "scanner_byte_size" in source


def test_artifact_worker_capability_migration_refuses_unsafe_downgrade():
    spec = importlib.util.spec_from_file_location(
        "artifact_worker_operation_capability", MIGRATION_PATH,
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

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
