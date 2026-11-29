"""Bind artifact availability to exact immutable object scan evidence.

Existing available artifacts without version-bound scan evidence cause the
migration to fail closed; they must be reconciled before this schema change.
"""
from alembic import op
import sqlalchemy as sa

revision = "b1c4d6e8f0a2"
down_revision = "aa1b2c3d4e5f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "artifacts",
        sa.Column("object_version", sa.String(length=256), nullable=True),
    )
    op.add_column(
        "artifacts",
        sa.Column("scanner_sha256", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "artifacts",
        sa.Column("scanner_byte_size", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "artifacts",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "artifacts",
        sa.Column("legal_hold", sa.Boolean(), nullable=False, server_default=sa.false()),
    )

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        invalid = bind.execute(sa.text("""
            SELECT count(*) FROM public.artifacts
            WHERE status = 'available'
              AND (
                object_version IS NULL
                OR scanner_sha256 IS NULL
                OR scanner_byte_size IS NULL
                OR scanner_sha256 IS DISTINCT FROM sha256
                OR scanner_byte_size IS DISTINCT FROM byte_size
              )
        """)).scalar_one()
    else:
        invalid = bind.execute(sa.text("""
            SELECT count(*) FROM artifacts
            WHERE status = 'available'
              AND (
                object_version IS NULL
                OR scanner_sha256 IS NULL
                OR scanner_byte_size IS NULL
                OR scanner_sha256 != sha256
                OR scanner_byte_size != byte_size
              )
        """)).scalar_one()
    if invalid:
        raise RuntimeError(
            "Cannot enforce exact artifact scan evidence: reconcile existing "
            "available artifacts with immutable object versions and scanner evidence first."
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
        "AND scanner_sha256 = sha256 AND scanner_byte_size = byte_size)",
    )


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: removing immutable object-version and scan "
        "evidence would weaken artifact integrity and deletion controls."
    )
