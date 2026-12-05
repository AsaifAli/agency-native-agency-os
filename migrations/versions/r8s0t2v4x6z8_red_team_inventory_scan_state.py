"""Persist workspace-scoped provider inventory scan continuation state."""
from alembic import op
import sqlalchemy as sa


revision = "r8s0t2v4x6z8"
down_revision = "q7r9s1u3w5y7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "red_team_evidence_inventory_scans",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("key_marker", sa.String(1024), nullable=True),
        sa.Column("version_marker", sa.String(1024), nullable=True),
        sa.Column("next_offset", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(16), nullable=False, server_default="ready"),
        sa.Column("page_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("version_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"],
            ondelete="RESTRICT", name="fk_red_team_evidence_inventory_scan_workspace_scope",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id",
            name="uq_red_team_evidence_inventory_scan_workspace",
        ),
        sa.CheckConstraint(
            "status IN ('ready','scanning','complete','failed')",
            name="ck_red_team_evidence_inventory_scan_status",
        ),
        sa.CheckConstraint("next_offset >= 0", name="ck_red_team_evidence_inventory_scan_offset"),
        sa.CheckConstraint("page_count >= 0", name="ck_red_team_evidence_inventory_scan_page_count"),
        sa.CheckConstraint("version_count >= 0", name="ck_red_team_evidence_inventory_scan_version_count"),
    )
    op.create_index(
        "ix_red_team_evidence_inventory_scan_status_updated",
        "red_team_evidence_inventory_scans", ["status", "updated_at"],
    )

    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(
        "ALTER TABLE public.red_team_evidence_inventory_scans ENABLE ROW LEVEL SECURITY"
    )
    op.execute(
        "ALTER TABLE public.red_team_evidence_inventory_scans FORCE ROW LEVEL SECURITY"
    )
    op.execute("""
        CREATE POLICY tenant_isolation
        ON public.red_team_evidence_inventory_scans
        USING (agency_os_private.user_has_workspace_access(
            org_id, workspace_id,
            nullif(current_setting('agency_os.user_id', true), '')
        ))
    """)
    op.execute("""
        REVOKE ALL ON TABLE public.red_team_evidence_inventory_scans
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        GRANT SELECT ON TABLE public.red_team_evidence_inventory_scans
        TO agency_os_app
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: inventory scan cursors are reconciliation state; "
        "use a reviewed forward migration."
    )
