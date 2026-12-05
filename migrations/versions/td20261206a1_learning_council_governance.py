"""Add measured learning governance and cumulative Council spend limits."""
from alembic import op
import sqlalchemy as sa

revision = "td20261206a1"
down_revision = ("u6b8d0f2a4c6", "td20261205e5")
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("council_sessions", sa.Column(
        "provider_budget_limit_minor", sa.Integer(), nullable=False, server_default="1500"))
    op.create_check_constraint(
        "ck_council_provider_budget_positive", "council_sessions",
        "provider_budget_limit_minor > 0 AND provider_budget_limit_minor <= 1000000")
    op.create_unique_constraint(
        "uq_learning_candidate_scope_id", "learning_candidates",
        ["org_id", "workspace_id", "id"])
    op.create_table(
        "learning_outcomes",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("candidate_id", sa.String(36), nullable=False),
        sa.Column("execution_id", sa.String(36), nullable=False),
        sa.Column("outcome_key", sa.String(80), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("evidence_reference", sa.String(240), nullable=False),
        sa.Column("idempotency_key", sa.String(160), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.String(36), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.UniqueConstraint("org_id", "workspace_id", "idempotency_key", name="uq_learning_outcome_idempotency"),
        sa.UniqueConstraint("org_id", "workspace_id", "candidate_id", "execution_id", "outcome_key", name="uq_learning_outcome_execution_metric"),
        sa.CheckConstraint("score >= 0 AND score <= 1", name="ck_learning_outcome_score"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"],
            ondelete="CASCADE", name="fk_learning_outcome_workspace_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "candidate_id"],
            ["learning_candidates.org_id", "learning_candidates.workspace_id", "learning_candidates.id"],
            ondelete="CASCADE", name="fk_learning_outcome_candidate_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "execution_id"],
            ["executions.org_id", "executions.workspace_id", "executions.id"],
            ondelete="RESTRICT", name="fk_learning_outcome_execution_scope"),
    )
    op.create_index("ix_learning_outcome_candidate_observed", "learning_outcomes",
        ["org_id", "workspace_id", "candidate_id", "observed_at"])
    op.create_table(
        "skill_evolution_proposals",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("candidate_id", sa.String(36), nullable=False),
        sa.Column("agent_id", sa.String(36), nullable=False),
        sa.Column("base_version_id", sa.String(36), nullable=False),
        sa.Column("resulting_version_id", sa.String(36), nullable=True),
        sa.Column("proposed_instructions", sa.Text(), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.String(160), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending_review"),
        sa.Column("created_by", sa.String(36), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("reviewed_by", sa.String(36), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("org_id", "workspace_id", "idempotency_key", name="uq_skill_evolution_idempotency"),
        sa.CheckConstraint("status IN ('pending_review','approved','rejected')", name="ck_skill_evolution_status"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"],
            ondelete="CASCADE", name="fk_skill_evolution_workspace_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "candidate_id"],
            ["learning_candidates.org_id", "learning_candidates.workspace_id", "learning_candidates.id"],
            ondelete="RESTRICT", name="fk_skill_evolution_candidate_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "agent_id"],
            ["agents.org_id", "agents.workspace_id", "agents.id"],
            ondelete="RESTRICT", name="fk_skill_evolution_agent_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "agent_id", "base_version_id"],
            ["agent_versions.org_id", "agent_versions.workspace_id", "agent_versions.agent_id", "agent_versions.id"],
            ondelete="RESTRICT", name="fk_skill_evolution_base_version_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "agent_id", "resulting_version_id"],
            ["agent_versions.org_id", "agent_versions.workspace_id", "agent_versions.agent_id", "agent_versions.id"],
            ondelete="RESTRICT", name="fk_skill_evolution_result_version_scope"),
    )
    op.create_index("ix_skill_evolution_scope_status", "skill_evolution_proposals",
        ["org_id", "workspace_id", "status", "created_at"])
    if op.get_bind().dialect.name == "postgresql":
        policy = """(
            session_user <> 'agency_os_worker'
            AND (
                agency_os_private.user_has_workspace_access(
                    org_id, workspace_id, nullif(current_setting('agency_os.user_id', true), '')
                )
                OR (
                    org_id = nullif(current_setting('agency_os.machine_org_id', true), '')
                    AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), '')
                )
            )
        )"""
        for table in ("learning_outcomes", "skill_evolution_proposals"):
            op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
            op.execute(f"CREATE POLICY tenant_isolation ON public.{table} USING ({policy}) WITH CHECK ({policy})")
            op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON public.{table} TO agency_os_app")
            op.execute(f"REVOKE ALL ON public.{table} FROM agency_os_worker")


def downgrade() -> None:
    raise RuntimeError("Unsafe downgrade refused: measured learning and skill evolution records are audit-relevant.")
