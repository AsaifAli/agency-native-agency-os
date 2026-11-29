import importlib.util
from pathlib import Path
from types import SimpleNamespace


def test_checkpoint_timestamp_rpc_is_capability_bound_and_checkpoint_role_only():
    migration_path = Path("migrations/versions/f6a8c0e2b4d6_audit_checkpoint_created_at.py")
    spec = importlib.util.spec_from_file_location("checkpoint_created_at_migration", migration_path)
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
    assert "SECURITY DEFINER" in sql
    assert "event.created_at" in sql
    assert "capability.token_hash = p_token_hash" in sql
    assert "capability.lease_generation = p_lease_generation" in sql
    assert "event.status = 'processing'" in sql
    assert "GRANT EXECUTE ON FUNCTION agency_os_checkpoint.read_audit_checkpoint_created_at" in sql
