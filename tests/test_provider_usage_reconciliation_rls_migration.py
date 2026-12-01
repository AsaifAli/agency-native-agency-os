from pathlib import Path
import importlib.util


ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = (
    ROOT / "migrations" / "versions"
    / "d4e6f8a0b2c4_provider_usage_terminal_reconciliation_rls.py"
)


def test_worker_reconciliation_rls_allows_only_terminal_execution_attempts():
    assert MIGRATION_PATH.is_file()
    spec = importlib.util.spec_from_file_location(
        "provider_usage_terminal_reconciliation_rls", MIGRATION_PATH
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    assert migration.revision == "d4e6f8a0b2c4"
    assert migration.down_revision == "c2d4e6f8a0b1"
    source = MIGRATION_PATH.read_text()
    assert "ALTER POLICY tenant_isolation" in source
    assert "ExecutionStatus" not in source
    assert "e.status::text IN ('succeeded', 'failed')" in source
    assert "a.status::text IN ('succeeded', 'abandoned', 'failed')" in source
    assert "e.status::text IN ('retry_wait', 'failed')" not in source
