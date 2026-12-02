"""Add immutable remediation submissions and independent retest records."""
from alembic import op
import sqlalchemy as sa


revision = "e9b1d3f5a7c2"
down_revision = "d4e6f8a0b2c4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_red_team_attempt_assessment_id",
        "red_team_scenario_attempts",
        ["org_id", "workspace_id", "assessment_id", "id"],
    )

    op.create_table(
        "red_team_finding_remediations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("finding_id", sa.String(36), nullable=False),
        sa.Column("remediation_commit_sha", sa.String(64), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("submitted_by_user_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "finding_id"],
            ["red_team_findings.org_id", "red_team_findings.workspace_id", "red_team_findings.id"],
            ondelete="RESTRICT", name="fk_red_team_remediation_finding_scope",
        ),
        sa.ForeignKeyConstraint(
            ["submitted_by_user_id"], ["users.id"],
            ondelete="RESTRICT", name="fk_red_team_remediation_submitter",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "id", name="uq_red_team_remediations_scope_id",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "finding_id", "id",
            name="uq_red_team_remediation_finding_id",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "finding_id", "remediation_commit_sha",
            name="uq_red_team_remediation_commit",
        ),
        sa.CheckConstraint(
            "remediation_commit_sha ~ '^[0-9a-f]{40}([0-9a-f]{24})?$'",
            name="ck_red_team_remediation_commit_sha",
        ),
    )
    op.create_index(
        "ix_red_team_remediations_finding_created",
        "red_team_finding_remediations",
        ["org_id", "workspace_id", "finding_id", "created_at"],
    )

    op.create_table(
        "red_team_finding_verifications",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("finding_id", sa.String(36), nullable=False),
        sa.Column("remediation_id", sa.String(36), nullable=False),
        sa.Column("assessment_id", sa.String(36), nullable=False),
        sa.Column("scenario_attempt_id", sa.String(36), nullable=False),
        sa.Column("verified_by_user_id", sa.String(36), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("evidence_references", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "finding_id"],
            ["red_team_findings.org_id", "red_team_findings.workspace_id", "red_team_findings.id"],
            ondelete="RESTRICT", name="fk_red_team_verification_finding_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "finding_id", "remediation_id"],
            [
                "red_team_finding_remediations.org_id",
                "red_team_finding_remediations.workspace_id",
                "red_team_finding_remediations.finding_id",
                "red_team_finding_remediations.id",
            ],
            ondelete="RESTRICT", name="fk_red_team_verification_remediation_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "assessment_id", "scenario_attempt_id"],
            [
                "red_team_scenario_attempts.org_id",
                "red_team_scenario_attempts.workspace_id",
                "red_team_scenario_attempts.assessment_id",
                "red_team_scenario_attempts.id",
            ],
            ondelete="RESTRICT", name="fk_red_team_verification_attempt_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "assessment_id"],
            ["red_team_assessments.org_id", "red_team_assessments.workspace_id", "red_team_assessments.id"],
            ondelete="RESTRICT", name="fk_red_team_verification_assessment_scope",
        ),
        sa.ForeignKeyConstraint(
            ["verified_by_user_id"], ["users.id"],
            ondelete="RESTRICT", name="fk_red_team_verification_reviewer",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "id", name="uq_red_team_verifications_scope_id",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "remediation_id", "scenario_attempt_id",
            name="uq_red_team_verification_attempt",
        ),
        sa.CheckConstraint(
            "outcome IN ('passed','failed')", name="ck_red_team_verification_outcome",
        ),
    )
    op.create_index(
        "ix_red_team_verifications_finding_created",
        "red_team_finding_verifications",
        ["org_id", "workspace_id", "finding_id", "created_at"],
    )

    if op.get_bind().dialect.name == "postgresql":
        predicate = """(
            agency_os_private.user_has_workspace_access(
                org_id, workspace_id,
                nullif(current_setting('agency_os.user_id', true), '')
            )
        )"""
        actor_columns = {
            "red_team_finding_remediations": "submitted_by_user_id",
            "red_team_finding_verifications": "verified_by_user_id",
        }
        for table, actor_column in actor_columns.items():
            op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
            op.execute(
                f"CREATE POLICY tenant_isolation ON public.{table} "
                f"USING {predicate} WITH CHECK ("
                f"{predicate} AND {actor_column} = "
                "nullif(current_setting('agency_os.user_id', true), '')"
                ")"
            )
            op.execute(f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC, agency_os_worker")
            op.execute(f"GRANT SELECT, INSERT ON TABLE public.{table} TO agency_os_app")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for table in ("red_team_finding_verifications", "red_team_finding_remediations"):
            op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON public.{table}")
            op.execute(f"ALTER TABLE public.{table} NO FORCE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE public.{table} DISABLE ROW LEVEL SECURITY")
    op.drop_table("red_team_finding_verifications")
    op.drop_index("ix_red_team_remediations_finding_created", table_name="red_team_finding_remediations")
    op.drop_table("red_team_finding_remediations")
    op.drop_constraint(
        "uq_red_team_attempt_assessment_id",
        "red_team_scenario_attempts",
        type_="unique",
    )
