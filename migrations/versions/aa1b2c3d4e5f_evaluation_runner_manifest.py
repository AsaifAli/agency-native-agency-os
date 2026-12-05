"""Persist signed evaluation runner manifests.

Revision ID: aa1b2c3d4e5f
Revises: z9d4f6a8b0c2
"""
from alembic import op
import sqlalchemy as sa
revision = "aa1b2c3d4e5f"
down_revision = "z9d4f6a8b0c2"
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.add_column("evaluation_runs", sa.Column("runner_manifest", sa.JSON(), nullable=True))

def downgrade() -> None:
    op.drop_column("evaluation_runs", "runner_manifest")
