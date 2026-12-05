"""Durable workspace-scoped deletion requests and RLS."""
from alembic import op
import sqlalchemy as sa

revision = "td20261206b2"
down_revision = "td20261206a1"
branch_labels = None
depends_on = None

def upgrade():
    op.create_table(
        "data_deletion_requests",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("target_kind", sa.String(40), nullable=False),
        sa.Column("target_id", sa.String(36), nullable=False),
        sa.Column("idempotency_key", sa.String(160), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("policy_version", sa.String(40), nullable=False, server_default="deletion-v1"),
        sa.Column("approval_id", sa.String(36), sa.ForeignKey("approvals.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("requested_by", sa.String(36), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("receipt_ref", sa.String(160), nullable=True),
        sa.Column("last_error_code", sa.String(80), nullable=True),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["org_id","workspace_id"],["workspaces.org_id","workspaces.id"],ondelete="CASCADE",name="fk_deletion_request_workspace"),
        sa.UniqueConstraint("org_id","workspace_id","idempotency_key",name="uq_deletion_request_idempotency"),
        sa.CheckConstraint("target_kind IN ('agent_session_metadata','tool_invocation_payload')",name="ck_deletion_request_target_kind"),
        sa.CheckConstraint("status IN ('queued','running','completed','manual_review')",name="ck_deletion_request_status"),
    )
    op.create_index("ix_deletion_request_scope_status","data_deletion_requests",["org_id","workspace_id","status","created_at"])
    if op.get_bind().dialect.name == "postgresql":
        policy = """((session_user = 'agency_os_worker' AND agency_os_private.worker_has_workspace_context(org_id, workspace_id)) OR (session_user <> 'agency_os_worker' AND (
          agency_os_private.user_has_workspace_access(org_id, workspace_id, nullif(current_setting('agency_os.user_id', true), ''))
          OR (org_id = nullif(current_setting('agency_os.machine_org_id', true), '') AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), ''))
        )))"""
        op.execute("ALTER TABLE public.data_deletion_requests ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE public.data_deletion_requests FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY tenant_isolation ON public.data_deletion_requests USING {policy} WITH CHECK {policy}")
        op.execute("GRANT SELECT, INSERT, UPDATE ON public.data_deletion_requests TO agency_os_app")
        op.execute("GRANT SELECT, UPDATE ON public.data_deletion_requests TO agency_os_worker")

def downgrade():
    raise RuntimeError("Unsafe downgrade refused: deletion receipts are durable governance evidence.")
