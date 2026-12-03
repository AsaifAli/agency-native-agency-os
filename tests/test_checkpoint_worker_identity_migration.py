"""Contract tests for independently authenticated checkpoint worker identities."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_checkpoint_identity_migration_excludes_shared_login_and_binds_all_rpcs():
    path = Path("migrations/versions/r5c6d7e8f9a0_checkpoint_worker_identity.py")
    spec = importlib.util.spec_from_file_location("checkpoint_worker_identity", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class FakeConnection:
        dialect = SimpleNamespace(name="postgresql")

    class FakeOperations:
        def __init__(self):
            self.executed = []

        def get_bind(self):
            return FakeConnection()

        def execute(self, statement):
            self.executed.append(str(statement))

    operations = FakeOperations()
    module.op = operations
    module.upgrade()
    sql = "\\n".join(operations.executed)

    assert "pg_get_functiondef" in sql
    assert "updated_count <> 7" in sql
    assert "session_user <> p_worker_id" in sql
    assert "session_user = " in sql
    assert "'''agency_os_checkpoint_worker'' OR " in sql
    assert "agency_os_checkpoint_worker_" in sql
    assert "ALTER ROLE" not in sql
    assert "GRANT CONNECT" not in sql
    assert "pg_catalog.pg_has_role(session_user" in sql


def test_checkpoint_identity_migration_is_forward_only():
    path = Path("migrations/versions/r5c6d7e8f9a0_checkpoint_worker_identity.py")
    spec = importlib.util.spec_from_file_location("checkpoint_worker_identity", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class FakeConnection:
        dialect = SimpleNamespace(name="postgresql")

    module.op = SimpleNamespace(get_bind=lambda: FakeConnection())
    with pytest.raises(RuntimeError, match="shared checkpoint login"):
        module.downgrade()
