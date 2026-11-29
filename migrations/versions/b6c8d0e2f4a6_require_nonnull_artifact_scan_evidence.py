"""Require non-null scanner evidence for available artifacts.

Revision ID: b6c8d0e2f4a6
Revises: ad4f8b2c6e10

SQL CHECK constraints accept UNKNOWN/NULL in both PostgreSQL and SQLite.
Explicit IS NOT NULL predicates are required to enforce the evidence contract.
"""
from alembic import op
import sqlalchemy as sa


revision = "b6c8d0e2f4a6"
down_revision = "ad4f8b2c6e10"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    invalid_available = bind.execute(sa.text("""
        SELECT count(*)
        FROM public.artifacts
        WHERE status = 'available'
          AND (
              object_version IS NULL
              OR scanner_sha256 IS NULL
              OR scanner_byte_size IS NULL
              OR scanner_sha256 IS DISTINCT FROM sha256
              OR scanner_byte_size IS DISTINCT FROM byte_size
          )
    """)).scalar_one()
    if invalid_available:
        raise RuntimeError(
            f"Refusing scanner evidence constraint update: {invalid_available} available "
            "artifact(s) lack complete object-version-bound scan evidence. "
            "Reconcile and rescan those objects before retrying."
        )

    op.drop_constraint(
        "ck_artifacts_available_requires_exact_scan_evidence",
        "artifacts",
        type_="check",
    )
    op.create_check_constraint(
        "ck_artifacts_available_requires_exact_scan_evidence",
        "artifacts",
        "status != 'available' OR (object_version IS NOT NULL "
        "AND scanner_sha256 IS NOT NULL AND scanner_byte_size IS NOT NULL "
        "AND scanner_sha256 = sha256 AND scanner_byte_size = byte_size)",
    )


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: weakening artifact scanner evidence validation "
        "could allow available artifacts without verifiable scan evidence."
    )
