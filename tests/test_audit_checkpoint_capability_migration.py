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
