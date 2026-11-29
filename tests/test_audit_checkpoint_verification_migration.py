"""Migration contract tests for isolated checkpoint chain verification."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace


def test_checkpoint_verified_snapshot_migration_executes_and_grants_only_rpc():
    migration_path = Path(
        "migrations/versions/e5a7c9d1f3b5_audit_checkpoint_verified_snapshot.py"
    )
    spec = importlib.util.spec_from_file_location(
        "checkpoint_verified_snapshot_migration", migration_path
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.revision == "e5a7c9d1f3b5"
    assert module.down_revision == "d4f6a8b0c2e4"

    class FakeConnection:
        dialect = SimpleNamespace(name="postgresql")

    class FakeOperations:
        def __init__(self):
            self.connection = FakeConnection()
            self.executed = []

        def get_bind(self):
            return self.connection

        def execute(self, statement):
            self.executed.append(str(statement))

    operations = FakeOperations()
    module.op = operations
    module.upgrade()

    sql = "\\n".join(operations.executed)
    assert "CREATE OR REPLACE FUNCTION agency_os_checkpoint.verify_audit_checkpoint_snapshot" in sql
    assert "SECURITY DEFINER" in sql
    assert "SET search_path = pg_catalog, public, agency_os_private" in sql
    assert "session_user <> 'agency_os_checkpoint_worker'" in sql
    assert "repeatable read', 'serializable" in sql
    assert "FULL OUTER JOIN public.audit_events" in sql
    assert "GRANT EXECUTE" in sql
    assert "TO agency_os_checkpoint_worker" in sql
    assert "audit.payload" not in sql
    assert len(operations.executed) == 4
