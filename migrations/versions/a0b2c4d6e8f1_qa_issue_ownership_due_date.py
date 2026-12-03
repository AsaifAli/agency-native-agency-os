"""Add QA issue ownership due-date tracking.

Revision ID: a0b2c4d6e8f1
Revises: z9d4f6a8b0c2
"""
from alembic import op
import sqlalchemy as sa

revision = "a0b2c4d6e8f1"
down_revision = "z9d4f6a8b0c2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "qa_issues",
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""
            GRANT UPDATE (assigned_to_user_id, due_at)
            ON TABLE public.qa_issues TO agency_os_app
        """)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""
            REVOKE UPDATE (assigned_to_user_id, due_at)
            ON TABLE public.qa_issues FROM agency_os_app
        """)
    op.drop_column("qa_issues", "due_at")
