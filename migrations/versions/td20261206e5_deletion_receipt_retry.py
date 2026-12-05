"""Add verifiable deletion receipts and bounded retry scheduling."""
from alembic import op
import sqlalchemy as sa

revision = "td20261206e5"
down_revision = "td20261206d4"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("data_deletion_requests", sa.Column("receipt_sha256", sa.String(64), nullable=True))
    op.add_column("data_deletion_requests", sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("data_deletion_requests", sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "ix_deletion_request_due", "data_deletion_requests",
        ["org_id", "workspace_id", "status", "next_attempt_at", "created_at"],
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""
            ALTER TABLE public.data_deletion_requests
            ADD CONSTRAINT ck_deletion_receipt_sha256
            CHECK (receipt_sha256 IS NULL OR length(receipt_sha256) = 64)
        """)


def downgrade():
    raise RuntimeError("Unsafe downgrade refused: deletion receipts are durable governance evidence.")
