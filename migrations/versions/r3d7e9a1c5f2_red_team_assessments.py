"""Persist authorized Red Team assessments, attempts and findings.

Revision ID: r3d7e9a1c5f2
Revises: d2e4f6a8b0c1
"""
from alembic import op
import sqlalchemy as sa

revision = "r3d7e9a1c5f2"
down_revision = "d2e4f6a8b0c1"
branch_labels = None
depends_on = None


TENANT_TABLES = (
    "red_team_assessments",
    "red_team_scenario_attempts",
    "red_team_findings",
)


def upgrade() -> None:
    op.create_table(
        "red_team_assessments",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("project_id", sa.String(36), nullable=False),
        sa.Column("approval_id", sa.String(36), nullable=False),
        sa.Column("authorization_ref", sa.String(160), nullable=False),
        sa.Column("authorized_by_user_id", sa.String(36), nullable=False),
        sa.Column("target_asset_ref", sa.String(240), nullable=False),
        sa.Column("commit_sha", sa.String(64), nullable=False),
        sa.Column("environment", sa.String(16), nullable=False),
        sa.Column("data_class", sa.String(16), nullable=False),
        sa.Column("pack_version", sa.String(40), nullable=False),
        sa.Column("scenario_ids", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="authorized"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by_user_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"], ondelete="CASCADE", name="fk_red_team_assessments_workspace_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "project_id"], ["projects.org_id", "projects.workspace_id", "projects.id"], ondelete="RESTRICT", name="fk_red_team_assessments_project_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "approval_id"], ["approvals.org_id", "approvals.workspace_id", "approvals.id"], ondelete="RESTRICT", name="fk_red_team_assessments_approval_scope"),
        sa.ForeignKeyConstraint(["authorized_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.UniqueConstraint("org_id", "workspace_id", "id", name="uq_red_team_assessments_scope_id"),
        sa.CheckConstraint("environment IN ('local','development','staging')", name="ck_red_team_assessment_environment"),
        sa.CheckConstraint("data_class IN ('public','synthetic')", name="ck_red_team_assessment_data_class"),
        sa.CheckConstraint("status IN ('authorized','queued','running','completed','incomplete','failed','cancelled')", name="ck_red_team_assessment_status"),
        sa.CheckConstraint("length(commit_sha) IN (40,64)", name="ck_red_team_assessment_commit_sha_length"),
    )
    op.create_index("ix_red_team_assessments_scope_status", "red_team_assessments", ["org_id", "workspace_id", "status"])

    op.create_table(
        "red_team_scenario_attempts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("assessment_id", sa.String(36), nullable=False),
        sa.Column("scenario_id", sa.String(120), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("evidence_references", sa.JSON(), nullable=False),
        sa.Column("error_code", sa.String(80)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "assessment_id"], ["red_team_assessments.org_id", "red_team_assessments.workspace_id", "red_team_assessments.id"], ondelete="CASCADE", name="fk_red_team_attempt_assessment_scope"),
        sa.UniqueConstraint("org_id", "workspace_id", "id", name="uq_red_team_attempts_scope_id"),
        sa.UniqueConstraint("org_id", "workspace_id", "assessment_id", "scenario_id", "attempt_number", name="uq_red_team_attempt_number"),
        sa.CheckConstraint("attempt_number > 0", name="ck_red_team_attempt_number_positive"),
        sa.CheckConstraint("status IN ('queued','claimed','running','passed','failed','not_tested','error','abandoned')", name="ck_red_team_attempt_status"),
    )
    op.create_index("ix_red_team_attempts_assessment_status", "red_team_scenario_attempts", ["org_id", "workspace_id", "assessment_id", "status"])

    op.create_table(
        "red_team_findings",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("assessment_id", sa.String(36), nullable=False),
        sa.Column("scenario_attempt_id", sa.String(36), nullable=False),
        sa.Column("finding_key", sa.String(160), nullable=False),
        sa.Column("title", sa.String(240), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("confidence", sa.String(16), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="open"),
        sa.Column("evidence_references", sa.JSON(), nullable=False),
        sa.Column("remediation_guidance", sa.Text(), nullable=False, server_default=""),
        sa.Column("qa_issue_id", sa.String(36)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "assessment_id"], ["red_team_assessments.org_id", "red_team_assessments.workspace_id", "red_team_assessments.id"], ondelete="CASCADE", name="fk_red_team_finding_assessment_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "scenario_attempt_id"], ["red_team_scenario_attempts.org_id", "red_team_scenario_attempts.workspace_id", "red_team_scenario_attempts.id"], ondelete="RESTRICT", name="fk_red_team_finding_attempt_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "qa_issue_id"], ["qa_issues.org_id", "qa_issues.workspace_id", "qa_issues.id"], ondelete="RESTRICT", name="fk_red_team_finding_qa_issue_scope"),
        sa.UniqueConstraint("org_id", "workspace_id", "id", name="uq_red_team_findings_scope_id"),
        sa.UniqueConstraint("org_id", "workspace_id", "assessment_id", "finding_key", name="uq_red_team_finding_key"),
        sa.CheckConstraint("severity IN ('critical','high','medium','low','info')", name="ck_red_team_finding_severity"),
        sa.CheckConstraint("confidence IN ('high','medium','low')", name="ck_red_team_finding_confidence"),
        sa.CheckConstraint("status IN ('open','confirmed','false_positive','remediated')", name="ck_red_team_finding_status"),
    )
    op.create_index("ix_red_team_findings_scope_status_severity", "red_team_findings", ["org_id", "workspace_id", "status", "severity"])

    if op.get_bind().dialect.name == "postgresql":
        predicate = """(
            agency_os_private.user_has_workspace_access(
                org_id, workspace_id,
                nullif(current_setting('agency_os.user_id', true), '')
            )
        )"""
        for table in TENANT_TABLES:
            op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
            op.execute(
                f"CREATE POLICY tenant_isolation ON public.{table} "
                f"USING {predicate} WITH CHECK {predicate}"
            )
            op.execute(f"REVOKE ALL ON TABLE public.{table} FROM agency_os_worker")
            op.execute(f"GRANT SELECT, INSERT ON TABLE public.{table} TO agency_os_app")
        op.execute("GRANT UPDATE (status, started_at, finished_at) ON public.red_team_assessments TO agency_os_app")
        op.execute("GRANT UPDATE (status, result, evidence_references, error_code, started_at, finished_at) ON public.red_team_scenario_attempts TO agency_os_app")
        op.execute("GRANT UPDATE (status, qa_issue_id) ON public.red_team_findings TO agency_os_app")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for table in reversed(TENANT_TABLES):
            op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON public.{table}")
            op.execute(f"ALTER TABLE public.{table} NO FORCE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE public.{table} DISABLE ROW LEVEL SECURITY")
    op.drop_table("red_team_findings")
    op.drop_table("red_team_scenario_attempts")
    op.drop_table("red_team_assessments")
