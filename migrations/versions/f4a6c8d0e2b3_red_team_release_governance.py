"""Add append-only founder-approved risk acceptance and release decisions."""
from alembic import op
import sqlalchemy as sa


revision = "f4a6c8d0e2b3"
down_revision = "e2f4a6c8d0b1"
branch_labels = None
depends_on = None


def _tenant_policy(table: str, actor_column: str) -> None:
    predicate = """agency_os_private.user_has_workspace_access(
        org_id, workspace_id,
        nullif(current_setting('agency_os.user_id', true), '')
    )"""
    op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON public.{table} "
        f"USING ({predicate}) WITH CHECK ({predicate} AND {actor_column} = "
        "nullif(current_setting('agency_os.user_id', true), ''))"
    )
    op.execute(f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC, agency_os_worker")
    op.execute(f"GRANT SELECT, INSERT ON TABLE public.{table} TO agency_os_app")
    # Remove inherited broad privileges explicitly: GRANT SELECT/INSERT alone
    # does not cancel privileges granted by earlier tenant migrations.
    op.execute(
        f"REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.{table} FROM agency_os_app"
    )


def upgrade() -> None:
    op.create_table(
        "red_team_finding_risk_acceptances",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("finding_id", sa.String(36), nullable=False),
        sa.Column("assessment_id", sa.String(36), nullable=False),
        sa.Column("approval_id", sa.String(36), nullable=False),
        sa.Column("accepted_commit_sha", sa.String(64), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("accepted_by_user_id", sa.String(36), nullable=False),
        sa.Column("founder_approver_user_id", sa.String(36), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "finding_id"],
            ["red_team_findings.org_id", "red_team_findings.workspace_id", "red_team_findings.id"],
            ondelete="RESTRICT", name="fk_red_team_risk_acceptance_finding_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "assessment_id"],
            ["red_team_assessments.org_id", "red_team_assessments.workspace_id", "red_team_assessments.id"],
            ondelete="RESTRICT", name="fk_red_team_risk_acceptance_assessment_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "approval_id"],
            ["approvals.org_id", "approvals.workspace_id", "approvals.id"],
            ondelete="RESTRICT", name="fk_red_team_risk_acceptance_approval_scope",
        ),
        sa.ForeignKeyConstraint(
            ["accepted_by_user_id"], ["users.id"],
            ondelete="RESTRICT", name="fk_red_team_risk_acceptance_actor",
        ),
        sa.ForeignKeyConstraint(
            ["founder_approver_user_id"], ["users.id"],
            ondelete="RESTRICT", name="fk_red_team_risk_acceptance_founder",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "id", name="uq_red_team_risk_acceptances_scope_id",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "finding_id", "approval_id",
            name="uq_red_team_risk_acceptance_approval",
        ),
        sa.CheckConstraint(
            "accepted_commit_sha ~ '^[0-9a-f]{40}([0-9a-f]{24})?$'",
            name="ck_red_team_risk_acceptance_commit",
        ),
        sa.CheckConstraint("expires_at > created_at", name="ck_red_team_risk_acceptance_expiry"),
    )
    op.create_index(
        "ix_red_team_risk_acceptances_finding_commit_expiry",
        "red_team_finding_risk_acceptances",
        ["org_id", "workspace_id", "finding_id", "accepted_commit_sha", "expires_at"],
    )

    op.create_table(
        "red_team_release_decisions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("assessment_id", sa.String(36), nullable=False),
        sa.Column("project_id", sa.String(36), nullable=False),
        sa.Column("approval_id", sa.String(36), nullable=True),
        sa.Column("target_asset_ref", sa.String(240), nullable=False),
        sa.Column("commit_sha", sa.String(64), nullable=False),
        sa.Column("environment", sa.String(16), nullable=False),
        sa.Column("pack_version", sa.String(40), nullable=False),
        sa.Column("data_class", sa.String(16), nullable=False),
        sa.Column("scenario_ids", sa.JSON(), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("blockers", sa.JSON(), nullable=False),
        sa.Column("idempotency_key", sa.String(160), nullable=False),
        sa.Column("decided_by_user_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "assessment_id"],
            ["red_team_assessments.org_id", "red_team_assessments.workspace_id", "red_team_assessments.id"],
            ondelete="RESTRICT", name="fk_red_team_release_decision_assessment_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id"],
            ["projects.org_id", "projects.workspace_id", "projects.id"],
            ondelete="RESTRICT", name="fk_red_team_release_decision_project_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "approval_id"],
            ["approvals.org_id", "approvals.workspace_id", "approvals.id"],
            ondelete="RESTRICT", name="fk_red_team_release_decision_approval_scope",
        ),
        sa.ForeignKeyConstraint(
            ["decided_by_user_id"], ["users.id"],
            ondelete="RESTRICT", name="fk_red_team_release_decision_actor",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "id", name="uq_red_team_release_decisions_scope_id",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "assessment_id", "idempotency_key",
            name="uq_red_team_release_decision_idempotency",
        ),
        sa.CheckConstraint(
            "environment IN ('local','development','staging')",
            name="ck_red_team_release_decision_environment",
        ),
        sa.CheckConstraint(
            "data_class IN ('public','synthetic')",
            name="ck_red_team_release_decision_data_class",
        ),
        sa.CheckConstraint(
            "commit_sha ~ '^[0-9a-f]{40}([0-9a-f]{24})?$'",
            name="ck_red_team_release_decision_commit",
        ),
        sa.CheckConstraint("outcome IN ('cleared','blocked')", name="ck_red_team_release_decision_outcome"),
        sa.CheckConstraint(
            "(outcome = 'cleared' AND approval_id IS NOT NULL) OR "
            "(outcome = 'blocked' AND approval_id IS NULL)",
            name="ck_red_team_release_decision_approval_outcome",
        ),
    )
    op.create_index(
        "ix_red_team_release_decisions_scope_created",
        "red_team_release_decisions",
        ["org_id", "workspace_id", "created_at"],
    )

    if op.get_bind().dialect.name == "postgresql":
        _tenant_policy("red_team_finding_risk_acceptances", "accepted_by_user_id")
        _tenant_policy("red_team_release_decisions", "decided_by_user_id")


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: release decisions and founder risk acceptances "
        "are append-only security governance records."
    )
