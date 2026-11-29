"""Contract for expired-assessment queue finalization."""
from pathlib import Path
import importlib.util

import pytest


ROOT = Path(__file__).resolve().parents[1]
MIGRATION_PATH = (
    ROOT / "migrations" / "versions"
    / "x6e8a0b2d4f5_red_team_expired_assessment_queue_finalization.py"
)


def test_expired_assessment_marks_unstarted_attempts_not_tested():
    source = MIGRATION_PATH.read_text()
    assert "IF recovery_action = 'assessment_expired' THEN" in source
    assert "SET status = 'not_tested'" in source
    assert "error_code = 'ASSESSMENT_EXPIRED'" in source
    assert "AND status = 'queued'" in source
    assert "finished_at = COALESCE(finished_at, clock_timestamp())" in source


def test_expiry_finalization_preserves_pending_worker_fence():
    source = MIGRATION_PATH.read_text()
    assert "status IN ('queued', 'claimed', 'running')" in source
    assert "NOT EXISTS (" in source
    assert "SET status = 'incomplete'" in source


def test_expiry_finalization_migration_is_chained_and_irreversible():
    spec = importlib.util.spec_from_file_location(
        "red_team_expired_assessment_queue_finalization", MIGRATION_PATH,
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    assert migration.revision == "x6e8a0b2d4f5"
    assert migration.down_revision == "w5d7f9a1c3e4"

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
