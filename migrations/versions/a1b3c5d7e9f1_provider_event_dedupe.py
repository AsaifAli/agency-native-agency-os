"""Deduplicate provider orchestration events in the append-only audit log.

Revision ID: a1b3c5d7e9f1
Revises: z9d4f6a8b0c2
"""
from alembic import op

revision = "a1b3c5d7e9f1"
down_revision = "z9d4f6a8b0c2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(
        """
        CREATE UNIQUE INDEX uq_audit_provider_orchestration_event
        ON public.audit_events (
            org_id,
            workspace_id,
            resource_id,
            (payload ->> 'provider_session_id'),
            (payload ->> 'provider_event_id')
        )
        WHERE event_type = 'execution.provider_orchestration_event'
          AND resource_type = 'execution'
          AND payload ->> 'provider_event_id' IS NOT NULL
        """
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP INDEX IF EXISTS public.uq_audit_provider_orchestration_event")
