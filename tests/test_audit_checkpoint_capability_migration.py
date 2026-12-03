import importlib.util
from pathlib import Path
from types import SimpleNamespace


def test_checkpoint_capability_migration_avoids_colon_bind_in_sqlalchemy_text():
    migration_path = Path("migrations/versions/b2d4f6a8c0e2_audit_checkpoint_capability_rpcs.py")
    spec = importlib.util.spec_from_file_location("checkpoint_capability_migration", migration_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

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
    assert "requested_sequence::text || chr(58) || '1'" in sql
    assert "requested_sequence::text || ':1'" not in sql


def test_checkpoint_snapshot_rpc_recomputes_full_chain_and_returns_minimal_material():
    migration_path = Path(
        "migrations/versions/e5a7c9d1f3b5_audit_checkpoint_verified_snapshot.py"
    )
    spec = importlib.util.spec_from_file_location(
        "checkpoint_verified_snapshot_migration", migration_path,
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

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

    assert "verify_audit_checkpoint_snapshot" in sql
    assert "session_user <> 'agency_os_checkpoint_worker'" in sql
    assert "current_setting('transaction_isolation')" in sql
    assert "FULL OUTER JOIN public.audit_events" in sql
    assert "pg_catalog.sha256" in sql
    assert "checkpoint_hash bytea" in sql
    assert "chain_valid boolean" in sql
    assert "audit.payload" not in sql.split("RETURNS TABLE", 1)[0]
    assert "GRANT EXECUTE" in sql
    assert "TO agency_os_checkpoint_worker" in sql
    assert "FOR UPDATE OF event, capability" not in sql
    assert ":MI" not in sql
    assert ":SS" not in sql
