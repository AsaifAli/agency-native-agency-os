"""Founder-approved client-scoped Claude commercial runtime grants."""
from alembic import op
import sqlalchemy as sa

revision = "w1c3e5a7b9d2"
down_revision = "td20261205e5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "client_runtime_authorizations",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("org_id", sa.String(length=36), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.Column("client_id", sa.String(length=36), nullable=False),
        sa.Column("machine_identity_id", sa.String(length=36), nullable=False),
        sa.Column("runtime", sa.String(length=80), nullable=False, server_default="claude_managed_agents"),
        sa.Column("data_class", sa.String(length=20), nullable=False, server_default="commercial"),
        sa.Column("purpose", sa.String(length=240), nullable=False),
        sa.Column("evidence_reference", sa.String(length=500), nullable=False),
        sa.Column("approval_id", sa.String(length=36), sa.ForeignKey("approvals.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("granted_by_user_id", sa.String(length=36), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("granted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_by_user_id", sa.String(length=36), sa.ForeignKey("users.id", ondelete="RESTRICT")),
        sa.Column("revocation_reason", sa.String(length=240)),
        sa.UniqueConstraint("org_id", "workspace_id", "id", name="uq_client_runtime_auth_scope_id"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "client_id"],
            ["clients.org_id", "clients.workspace_id", "clients.id"],
            ondelete="CASCADE", name="fk_client_runtime_auth_client_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "machine_identity_id"],
            ["machine_identities.org_id", "machine_identities.workspace_id", "machine_identities.id"],
            ondelete="CASCADE", name="fk_client_runtime_auth_identity_scope"),
        sa.CheckConstraint("runtime = 'claude_managed_agents'", name="ck_client_runtime_auth_runtime"),
        sa.CheckConstraint("data_class = 'commercial'", name="ck_client_runtime_auth_data_class"),
        sa.CheckConstraint("expires_at > granted_at", name="ck_client_runtime_auth_expiry"),
    )
    op.create_index("ix_client_runtime_auth_scope_active", "client_runtime_authorizations",
                    ["org_id", "workspace_id", "client_id", "revoked_at", "expires_at"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE public.client_runtime_authorizations ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE public.client_runtime_authorizations FORCE ROW LEVEL SECURITY")
        op.execute("""
            CREATE POLICY tenant_isolation ON public.client_runtime_authorizations
            USING (
                org_id = nullif(current_setting('agency_os.machine_org_id', true), '')
                AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), '')
                OR agency_os_private.user_has_org_access(
                    org_id, nullif(current_setting('agency_os.user_id', true), '')
                )
            )
            WITH CHECK (
                org_id = nullif(current_setting('agency_os.machine_org_id', true), '')
                AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), '')
                OR agency_os_private.user_has_org_access(
                    org_id, nullif(current_setting('agency_os.user_id', true), '')
                )
            )
        """)
        op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.client_runtime_authorizations TO agency_os_app")
        op.execute("GRANT SELECT ON public.client_runtime_authorizations TO agency_os_worker")


def downgrade() -> None:
    raise RuntimeError("Unsafe downgrade refused: client runtime authorization history must remain auditable.")
