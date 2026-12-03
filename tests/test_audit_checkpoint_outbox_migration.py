"""Regression tests for checkpoint producer migration SQL construction."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = (
    ROOT / "migrations" / "versions"
    / "a2c4e6f8b0d2_audit_checkpoint_outbox_producer.py"
)


def test_checkpoint_idempotency_suffix_avoids_sqlalchemy_bind_parsing():
    source = MIGRATION.read_text(encoding="utf-8")
    assert source.count("chr(58) || '1'") == 2
    assert source.count("exec_driver_sql") >= 2
    assert "|| ':1'" not in source
    assert "mod(new.chain_sequence, 100)" in source.lower()
    assert "new.chain_sequence % 100" not in source.lower()
