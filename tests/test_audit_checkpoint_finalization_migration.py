import importlib.util
from pathlib import Path
from types import SimpleNamespace


def test_checkpoint_finalization_idempotency_migration_executes_both_rpcs():
    migration_path = Path("migrations/versions/d4f6a8b0c2e4_audit_checkpoint_finalization_idempotency.py")
    spec = importlib.util.spec_from_file_location("checkpoint_finalization_idempotency_migration", migration_path)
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

    assert len(operations.executed) == 2
    assert "complete_audit_checkpoint" in operations.executed[0]
    assert "fail_audit_checkpoint" in operations.executed[1]
    assert "event.status = 'published'" in operations.executed[0]
    assert "capability.completed_at IS NOT NULL" in operations.executed[0]
