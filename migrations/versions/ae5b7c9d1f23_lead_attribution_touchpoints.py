"""Add append-only lead attribution touchpoints.

Revision ID: ae5b7c9d1f23
Revises: ad4f8b2c6e10
"""
from alembic import op
import sqlalchemy as sa

revision = "ae5b7c9d1f23"
down_revision = "ad4f8b2c6e10"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "lead_attribution_touchpoints",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("lead_id", sa.String(36), nullable=False),
        sa.Column("idempotency_key", sa.String(160), nullable=False),
        sa.Column("source", sa.String(120), nullable=False),
        sa.Column("medium", sa.String(80), nullable=False, server_default=""),
        sa.Column("campaign", sa.String(160), nullable=False, server_default=""),
        sa.Column("campaign_id", sa.String(160), nullable=False, server_default=""),
        sa.Column("referrer_url", sa.String(500), nullable=False, server_default=""),
        sa.Column("landing_page_url", sa.String(500), nullable=False, server_default=""),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(36), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "lead_id"],
            ["leads.org_id", "leads.workspace_id", "leads.id"],
            ondelete="CASCADE", name="fk_lead_attribution_lead_scope",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "lead_id", "idempotency_key",
            name="uq_lead_attribution_idempotency",
        ),
        sa.CheckConstraint("length(trim(source)) > 0", name="ck_lead_attribution_source_nonempty"),
    )
    op.create_index(
        "ix_lead_attribution_scope_lead_time",
        "lead_attribution_touchpoints",
        ["org_id", "workspace_id", "lead_id", "occurred_at"],
    )
    op.create_index("ix_lead_attribution_touchpoints_org_id", "lead_attribution_touchpoints", ["org_id"])
    op.create_index("ix_lead_attribution_touchpoints_workspace_id", "lead_attribution_touchpoints", ["workspace_id"])
    op.create_index("ix_lead_attribution_touchpoints_lead_id", "lead_attribution_touchpoints", ["lead_id"])

    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE public.lead_attribution_touchpoints ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE public.lead_attribution_touchpoints FORCE ROW LEVEL SECURITY")
        op.execute("""
            CREATE POLICY tenant_isolation ON public.lead_attribution_touchpoints
            USING (
                agency_os_private.user_has_org_access(
                    org_id, nullif(current_setting('agency_os.user_id', true), '')
                )
            )
            WITH CHECK (
                agency_os_private.user_has_org_access(
                    org_id, nullif(current_setting('agency_os.user_id', true), '')
                )
            )
        """)
        op.execute("GRANT SELECT, INSERT ON TABLE public.lead_attribution_touchpoints TO agency_os_app")
        op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.lead_attribution_touchpoints FROM PUBLIC, agency_os_app, agency_os_worker")
        op.execute("""
            CREATE OR REPLACE FUNCTION agency_os_private.reject_lead_attribution_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog, public, agency_os_private
            AS $function$
            BEGIN
                RAISE EXCEPTION 'lead attribution touchpoints are append-only'
                    USING ERRCODE = '55000';
            END
            $function$
        """)
        op.execute("""
            ALTER FUNCTION agency_os_private.reject_lead_attribution_mutation()
            OWNER TO agency_os_migrator
        """)
        op.execute("""
            REVOKE ALL ON FUNCTION agency_os_private.reject_lead_attribution_mutation()
            FROM PUBLIC
        """)
        op.execute("""
            CREATE TRIGGER lead_attribution_append_only
            BEFORE UPDATE OR DELETE ON public.lead_attribution_touchpoints
            FOR EACH ROW
            EXECUTE FUNCTION agency_os_private.reject_lead_attribution_mutation()
        """)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS lead_attribution_append_only ON public.lead_attribution_touchpoints")
        op.execute("DROP FUNCTION IF EXISTS agency_os_private.reject_lead_attribution_mutation()")
        op.execute("DROP POLICY IF EXISTS tenant_isolation ON public.lead_attribution_touchpoints")
    op.drop_index("ix_lead_attribution_touchpoints_lead_id", table_name="lead_attribution_touchpoints")
    op.drop_index("ix_lead_attribution_touchpoints_workspace_id", table_name="lead_attribution_touchpoints")
    op.drop_index("ix_lead_attribution_touchpoints_org_id", table_name="lead_attribution_touchpoints")
    op.drop_index("ix_lead_attribution_scope_lead_time", table_name="lead_attribution_touchpoints")
    op.drop_table("lead_attribution_touchpoints")
