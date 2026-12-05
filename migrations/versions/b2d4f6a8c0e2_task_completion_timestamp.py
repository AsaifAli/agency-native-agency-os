"""Persist the time a task actually reaches successful completion.

Revision ID: b2d4f6a8c0e2
Revises: p1q3r5s7t9u1
"""
from alembic import op
import sqlalchemy as sa


revision = "b2d4f6a8c0e2"
down_revision = "p1q3r5s7t9u1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tasks",
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_task_scope_completed_at",
        "tasks",
        ["org_id", "workspace_id", "completed_at"],
    )
    # Backfill only from authoritative successful execution timestamps. Do not
    # invent a completion time from created_at for legacy/manual tasks.
    op.execute(sa.text("""
        UPDATE tasks
        SET completed_at = (
            SELECT MAX(executions.finished_at)
            FROM executions
            WHERE executions.org_id = tasks.org_id
              AND executions.workspace_id = tasks.workspace_id
              AND executions.task_id = tasks.id
              AND executions.status = 'succeeded'
              AND executions.finished_at IS NOT NULL
        )
        WHERE tasks.status IN ('succeeded', 'completed', 'done')
          AND EXISTS (
            SELECT 1
            FROM executions
            WHERE executions.org_id = tasks.org_id
              AND executions.workspace_id = tasks.workspace_id
              AND executions.task_id = tasks.id
              AND executions.status = 'succeeded'
              AND executions.finished_at IS NOT NULL
          )
    """))


def downgrade() -> None:
    op.drop_index("ix_task_scope_completed_at", table_name="tasks")
    op.drop_column("tasks", "completed_at")
