import importlib.util
from pathlib import Path
from types import SimpleNamespace


def test_checkpoint_migration_avoids_sqlalchemy_bind_parsing_in_idempotency_keys():
    migration_path = Path("migrations/versions/a2c4e6f8b0d2_audit_checkpoint_outbox_producer.py")
    spec = importlib.util.spec_from_file_location("checkpoint_producer_migration", migration_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class FakeConnection:
        dialect = SimpleNamespace(name="postgresql")

        def __init__(self):
            self.driver_sql = []

        def exec_driver_sql(self, statement):
            self.driver_sql.append(statement)

    class FakeOperations:
        def __init__(self):
            self.connection = FakeConnection()
            self.executed = []

        def get_bind(self):
            return self.connection

        def execute(self, statement):
            self.executed.append(statement)

    operations = FakeOperations()
    module.op = operations
    module.upgrade()

    assert len(operations.connection.driver_sql) == 2
    assert any("head.last_sequence::text || chr(58) || '1'" in sql for sql in operations.connection.driver_sql)
    assert any("NEW.chain_sequence::text || chr(58) || '1'" in sql for sql in operations.connection.driver_sql)
    assert all(":1" not in sql for sql in operations.connection.driver_sql + operations.executed)
    assert "IF mod(NEW.chain_sequence, 100) <> 0 THEN" in "\n".join(operations.connection.driver_sql)
