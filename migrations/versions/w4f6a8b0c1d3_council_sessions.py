"""Persist LLM Council sessions and independently executed participants."""
from alembic import op
import sqlalchemy as sa

revision = "w4f6a8b0c1d3"
down_revision = "w3e5f7a9b1c2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "council_sessions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_task_id", sa.String(36), nullable=False),
        sa.Column("client_id", sa.String(36), nullable=True),
        sa.Column("chairman_client_runtime_authorization_id", sa.String(36), nullable=True),
        sa.Column("created_by", sa.String(36), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("chairman_agent_id", sa.String(36), nullable=False),
        sa.Column("stage", sa.String(24), nullable=False, server_default="advisor"),
        sa.Column("status", sa.String(24), nullable=False, server_default="running"),
        sa.Column("question_sha256", sa.String(64), nullable=False),
        sa.Column("decision_question", sa.Text(), nullable=False),
        sa.Column("source_references", sa.JSON(), nullable=False, server_default=sa.text("'[]'")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("org_id", "workspace_id", "id", name="uq_council_session_scope_id"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "source_task_id"],
            ["tasks.org_id", "tasks.workspace_id", "tasks.id"],
            ondelete="RESTRICT", name="fk_council_session_source_task_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "client_id"],
            ["clients.org_id", "clients.workspace_id", "clients.id"],
            ondelete="RESTRICT", name="fk_council_session_client_scope"),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "chairman_client_runtime_authorization_id", "client_id"],
            ["client_runtime_authorizations.org_id", "client_runtime_authorizations.workspace_id",
             "client_runtime_authorizations.id", "client_runtime_authorizations.client_id"],
            ondelete="RESTRICT", name="fk_council_session_chairman_authorization_scope"),
        sa.CheckConstraint("stage IN ('advisor', 'peer_review', 'chairman', 'completed')", name="ck_council_session_stage"),
        sa.CheckConstraint("status IN ('running', 'partial', 'completed', 'cancelling', 'cancelled', 'failed')", name="ck_council_session_status"),
        sa.CheckConstraint("length(question_sha256) = 64", name="ck_council_question_sha256"),
        sa.CheckConstraint("(client_id IS NULL AND chairman_client_runtime_authorization_id IS NULL) OR (client_id IS NOT NULL AND chairman_client_runtime_authorization_id IS NOT NULL)", name="ck_council_client_authorization_pair"),
    )
    op.create_index("ix_council_session_scope_status", "council_sessions", ["org_id", "workspace_id", "status", "created_at"])
    op.create_table(
        "council_participants",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("council_session_id", sa.String(36), nullable=False),
        sa.Column("wave", sa.String(24), nullable=False),
        sa.Column("agent_id", sa.String(36), nullable=False),
        sa.Column("agent_version_id", sa.String(36), nullable=False),
        sa.Column("client_id", sa.String(36), nullable=True),
        sa.Column("client_runtime_authorization_id", sa.String(36), nullable=True),
        sa.Column("task_id", sa.String(36), nullable=False),
        sa.Column("execution_id", sa.String(36), nullable=False),
        sa.Column("anonymous_label", sa.String(4), nullable=True),
        sa.Column("lens", sa.String(32), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="queued"),
        sa.Column("result_sha256", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("org_id", "workspace_id", "id", name="uq_council_participant_scope_id"),
        sa.UniqueConstraint("org_id", "workspace_id", "council_session_id", "wave", "agent_id", name="uq_council_participant_wave_agent"),
        sa.UniqueConstraint("org_id", "workspace_id", "execution_id", name="uq_council_participant_execution"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "council_session_id"],
            ["council_sessions.org_id", "council_sessions.workspace_id", "council_sessions.id"],
            ondelete="CASCADE", name="fk_council_participant_session_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "client_id"],
            ["clients.org_id", "clients.workspace_id", "clients.id"],
            ondelete="RESTRICT", name="fk_council_participant_client_scope"),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "client_runtime_authorization_id", "client_id"],
            ["client_runtime_authorizations.org_id", "client_runtime_authorizations.workspace_id",
             "client_runtime_authorizations.id", "client_runtime_authorizations.client_id"],
            ondelete="RESTRICT", name="fk_council_participant_authorization_scope"),
        sa.CheckConstraint(
            "(client_id IS NULL AND chairman_client_runtime_authorization_id IS NULL) OR "
            "(client_id IS NOT NULL AND chairman_client_runtime_authorization_id IS NOT NULL)",
            name="ck_council_participant_client_authorization_pair"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "agent_id", "agent_version_id"],
            ["agent_versions.org_id", "agent_versions.workspace_id", "agent_versions.agent_id", "agent_versions.id"],
            ondelete="RESTRICT", name="fk_council_participant_agent_version_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "task_id"],
            ["tasks.org_id", "tasks.workspace_id", "tasks.id"],
            ondelete="RESTRICT", name="fk_council_participant_task_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "execution_id"],
            ["executions.org_id", "executions.workspace_id", "executions.id"],
            ondelete="RESTRICT", name="fk_council_participant_execution_scope"),
        sa.CheckConstraint("wave IN ('advisor', 'peer_review', 'chairman')", name="ck_council_participant_wave"),
        sa.CheckConstraint("status IN ('queued', 'claimed', 'running', 'retry_wait', 'paused', 'succeeded', 'failed', 'cancelled')", name="ck_council_participant_status"),
        sa.CheckConstraint("lens IN ('contrarian', 'first_principles', 'expansionist', 'outsider', 'executor', 'peer_reviewer', 'chairman')", name="ck_council_participant_lens"),
        sa.CheckConstraint("anonymous_label IS NULL OR anonymous_label IN ('A','B','C','D','E')", name="ck_council_participant_label"),
        sa.CheckConstraint("result_sha256 IS NULL OR length(result_sha256) = 64", name="ck_council_participant_result_digest"),
    )
    op.create_index("ix_council_participant_scope_wave_status", "council_participants", ["org_id", "workspace_id", "council_session_id", "wave", "status"])
    if op.get_bind().dialect.name == "postgresql":
        for table in ("council_sessions", "council_participants"):
            op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
            predicate = """(
                agency_os_private.user_has_org_access(
                    org_id, nullif(current_setting('agency_os.user_id', true), '')
                )
                OR (
                    org_id = nullif(current_setting('agency_os.machine_org_id', true), '')
                    AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), '')
                )
            )"""
            op.execute(f"CREATE POLICY tenant_isolation ON public.{table} USING {predicate} WITH CHECK {predicate}")
        op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE public.council_sessions, public.council_participants TO agency_os_app")
        op.execute("GRANT SELECT, UPDATE ON TABLE public.council_sessions, public.council_participants TO agency_os_worker")


def downgrade() -> None:
    raise RuntimeError("Unsafe downgrade refused: Council execution and review history must remain auditable.")
