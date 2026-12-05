"""Persist Claude provider child threads as tenant-scoped OS lifecycle records.

Revision ID: td20261205b2
Revises: td20261205a1
"""
from alembic import op
import sqlalchemy as sa

revision = "td20261205b2"
down_revision = "td20261205a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "provider_child_executions",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.Column("parent_execution_id", sa.String(length=36), nullable=False),
        sa.Column("provider_session_id", sa.String(length=200), nullable=False),
        sa.Column("provider_thread_id", sa.String(length=200), nullable=False),
        sa.Column("provider_agent_name", sa.String(length=120), nullable=True),
        sa.Column("os_agent_id", sa.String(length=36), nullable=True),
        sa.Column("os_agent_version_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("first_provider_event_id", sa.String(length=200), nullable=False),
        sa.Column("last_provider_event_id", sa.String(length=200), nullable=False),
        sa.Column("last_provider_event_type", sa.String(length=80), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "parent_execution_id"],
            ["executions.org_id", "executions.workspace_id", "executions.id"],
            ondelete="RESTRICT",
            name="fk_provider_child_execution_parent_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "os_agent_id", "os_agent_version_id"],
            ["agent_versions.org_id", "agent_versions.workspace_id", "agent_versions.agent_id", "agent_versions.id"],
            ondelete="RESTRICT",
            name="fk_provider_child_execution_agent_version_scope",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "parent_execution_id", "provider_thread_id",
            name="uq_provider_child_execution_thread",
        ),
        sa.CheckConstraint(
            "status IN ('created', 'running', 'idle', 'rescheduled', 'terminated')",
            name="ck_provider_child_execution_status",
        ),
        sa.CheckConstraint(
            "(os_agent_id IS NULL AND os_agent_version_id IS NULL) OR "
            "(os_agent_id IS NOT NULL AND os_agent_version_id IS NOT NULL)",
            name="ck_provider_child_execution_agent_pair",
        ),
    )
    op.create_index(
        "ix_provider_child_execution_scope_status",
        "provider_child_executions",
        ["org_id", "workspace_id", "status", "created_at"],
    )
    op.create_index(
        "ix_provider_child_execution_parent",
        "provider_child_executions",
        ["parent_execution_id"],
    )

    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE public.provider_child_executions ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE public.provider_child_executions FORCE ROW LEVEL SECURITY")
        predicate = """
            (
                agency_os_private.user_has_org_access(
                    org_id, nullif(current_setting('agency_os.user_id', true), '')
                )
                OR (
                    org_id = nullif(current_setting('agency_os.machine_org_id', true), '')
                    AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), '')
                )
            )
        """
        op.execute(
            "CREATE POLICY tenant_isolation ON public.provider_child_executions "
            f"USING {predicate} WITH CHECK {predicate}"
        )
        op.execute(
            "GRANT SELECT, INSERT, UPDATE ON TABLE public.provider_child_executions "
            "TO agency_os_app, agency_os_worker"
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP POLICY IF EXISTS tenant_isolation ON public.provider_child_executions")
        op.execute("ALTER TABLE public.provider_child_executions NO FORCE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE public.provider_child_executions DISABLE ROW LEVEL SECURITY")
    op.drop_index("ix_provider_child_execution_parent", table_name="provider_child_executions")
    op.drop_index("ix_provider_child_execution_scope_status", table_name="provider_child_executions")
    op.drop_table("provider_child_executions")
