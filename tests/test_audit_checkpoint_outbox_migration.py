"""Regression tests for checkpoint producer migration SQL construction."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = (
    ROOT / "migrations" / "versions"
    / "a2c4e6f8b0d2_audit_checkpoint_outbox_producer.py"
)


def test_checkpoint_idempotency_suffix_uses_driver_sql_not_bind_parsing():
    source = MIGRATION.read_text(encoding="utf-8")
    assert source.count("|| ':1'") == 2
    assert source.count("exec_driver_sql") >= 2
