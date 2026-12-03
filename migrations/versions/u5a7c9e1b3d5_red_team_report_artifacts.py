"""Persist signed Red Team report snapshots with tenant RLS and append-only guard."""
from alembic import op
import sqlalchemy as sa


revision = "u5a7c9e1b3d5"
down_revision = "u4v6x8z0a2c4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "red_team_report_artifacts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("assessment_id", sa.String(36), nullable=False),
        sa.Column("report_type", sa.String(16), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("signer_id", sa.String(64), nullable=False),
        sa.Column("signed_envelope", sa.JSON(), nullable=False),
        sa.Column("created_by_user_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "assessment_id"],
            ["red_team_assessments.org_id", "red_team_assessments.workspace_id", "red_team_assessments.id"],
            ondelete="RESTRICT",
            name="fk_red_team_report_artifact_assessment_scope",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"], ["users.id"],
            ondelete="RESTRICT",
            name="fk_red_team_report_artifact_creator",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "id",
            name="uq_red_team_report_artifacts_scope_id",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "assessment_id", "report_type", "sha256",
            name="uq_red_team_report_artifact_snapshot",
        ),
        sa.CheckConstraint(
            "report_type IN ('technical','executive')",
            name="ck_red_team_report_artifact_type",
        ),
        sa.CheckConstraint(
            "sha256 ~ '^[a-f0-9]{64}$'",
            name="ck_red_team_report_artifact_sha256",
        ),
        sa.CheckConstraint(
            "length(signer_id) BETWEEN 1 AND 64",
            name="ck_red_team_report_artifact_signer",
        ),
    )
    op.create_index(
        "ix_red_team_report_artifact_scope_created",
        "red_team_report_artifacts",
        ["org_id", "workspace_id", "assessment_id", "report_type", "created_at"],
    )

    if op.get_bind().dialect.name == "postgresql":
        predicate = """agency_os_private.user_has_workspace_access(
            org_id, workspace_id,
            nullif(current_setting('agency_os.user_id', true), '')
        )"""
        op.execute("ALTER TABLE public.red_team_report_artifacts ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE public.red_team_report_artifacts FORCE ROW LEVEL SECURITY")
        op.execute(
            "CREATE POLICY tenant_isolation ON public.red_team_report_artifacts "
            f"USING ({predicate}) WITH CHECK ({predicate} AND created_by_user_id = "
            "nullif(current_setting('agency_os.user_id', true), ''))"
        )
        op.execute(
            "REVOKE ALL ON TABLE public.red_team_report_artifacts "
            "FROM PUBLIC, agency_os_worker"
        )
        op.execute(
            "GRANT SELECT, INSERT ON TABLE public.red_team_report_artifacts TO agency_os_app"
        )
        op.execute(
            "REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.red_team_report_artifacts "
            "FROM agency_os_app"
        )
        op.execute("""
            CREATE OR REPLACE FUNCTION agency_os_private.reject_red_team_report_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            SET search_path = pg_catalog
            AS $$
            BEGIN
                RAISE EXCEPTION 'Red Team report artifacts are append-only';
            END;
            $$
        """)
        op.execute("""
            REVOKE ALL ON FUNCTION
            agency_os_private.reject_red_team_report_mutation() FROM PUBLIC
        """)
        op.execute("""
            CREATE TRIGGER red_team_report_artifacts_append_only
            BEFORE UPDATE OR DELETE ON public.red_team_report_artifacts
            FOR EACH ROW EXECUTE FUNCTION
            agency_os_private.reject_red_team_report_mutation()
        """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: signed Red Team report snapshots are immutable audit artifacts."
    )
