"""Bind artifact availability to immutable object-version scan evidence.

Revision ID: z9d4f6a8b0c2
Revises: z8b2d4f6a1c3
"""
from alembic import op
import sqlalchemy as sa

revision = "z9d4f6a8b0c2"
down_revision = ("z8b2d4f6a1c3", "f0a1b2c3d4e5")
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("artifacts", sa.Column("object_version", sa.String(length=256), nullable=True))
    op.add_column("artifacts", sa.Column("scanner_sha256", sa.String(length=64), nullable=True))
    op.add_column("artifacts", sa.Column("scanner_byte_size", sa.BigInteger(), nullable=True))
    op.add_column(
        "artifacts",
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
    )
    op.add_column(
        "artifacts",
        sa.Column("legal_hold", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )

    bind = op.get_bind()
    unverifiable_available = bind.execute(sa.text("""
        SELECT count(*)
        FROM artifacts
        WHERE status = 'available'
          AND (
              object_version IS NULL
              OR scanner_sha256 IS NULL
              OR scanner_byte_size IS NULL
              OR scanner_sha256 IS DISTINCT FROM sha256
              OR scanner_byte_size IS DISTINCT FROM byte_size
          )
    """)).scalar_one()
    if unverifiable_available:
        raise RuntimeError(
            f"Refusing artifact evidence migration: {unverifiable_available} available "
            "artifact(s) lack exact object-version-bound scan evidence. Reconcile "
            "and rescan those objects before retrying; do not silently grandfather them."
        )

    op.create_check_constraint(
        "ck_artifacts_scanner_sha256_length",
        "artifacts",
        "scanner_sha256 IS NULL OR length(scanner_sha256) = 64",
    )
    op.create_check_constraint(
        "ck_artifacts_scanner_byte_size_nonnegative",
        "artifacts",
        "scanner_byte_size IS NULL OR scanner_byte_size >= 0",
    )
    op.create_check_constraint(
        "ck_artifacts_version_positive",
        "artifacts",
        "version > 0",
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
        "Unsafe downgrade refused: dropping scanner evidence or legal-hold "
        "metadata could invalidate artifact integrity and deletion controls."
    )
