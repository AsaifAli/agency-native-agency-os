"""Create durable workspace-scoped operational alerts with capability RLS."""

from alembic import op
import sqlalchemy as sa

revision = "a1b2c3d4e5f6"
down_revision = "z8b2d4f6a1c3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "operational_alerts",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.Column("source", sa.String(length=40), nullable=False),
        sa.Column("alert_key", sa.String(length=80), nullable=False),
        sa.Column("severity", sa.String(length=16), server_default="warning", nullable=False),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
        sa.Column("facts", sa.JSON(), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("occurrence_count", sa.Integer(), server_default="1", nullable=False),
        sa.Column("first_observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acknowledged_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"],
            ondelete="CASCADE", name="fk_operational_alert_workspace_scope",
        ),
        sa.ForeignKeyConstraint(
            ["acknowledged_by_user_id"], ["users.id"],
            ondelete="RESTRICT", name="fk_operational_alert_acknowledged_by",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "source", "alert_key",
            name="uq_operational_alert_workspace_identity",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "id",
            name="uq_operational_alert_scope_id",
        ),
        sa.CheckConstraint("source IN ('outbox')", name="ck_operational_alert_source"),
        sa.CheckConstraint(
            "alert_key IN ('pending_age_exceeded','expired_leases_detected',"
            "'dead_letter_threshold_exceeded','exhausted_pending_detected')",
            name="ck_operational_alert_key",
        ),
        sa.CheckConstraint("severity IN ('warning','critical')", name="ck_operational_alert_severity"),
        sa.CheckConstraint("status IN ('active','acknowledged','resolved')", name="ck_operational_alert_status"),
        sa.CheckConstraint("occurrence_count >= 1", name="ck_operational_alert_occurrence_count"),
    )
    op.create_index(
        "ix_operational_alerts_scope_status_last_seen",
        "operational_alerts",
        ["org_id", "workspace_id", "status", "last_observed_at"],
    )

    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("ALTER TABLE public.operational_alerts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.operational_alerts FORCE ROW LEVEL SECURITY")
    user_id = "nullif(current_setting('agency_os.user_id', true), '')"
    human = (
        "agency_os_private.user_has_workspace_access("
        f"org_id, workspace_id, {user_id})"
    )
    machine = (
        "(session_user <> 'agency_os_worker' "
        "AND org_id = nullif(current_setting('agency_os.machine_org_id', true), '') "
        "AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), ''))"
    )
    worker = (
        "(session_user = 'agency_os_worker' AND "
        "(agency_os_private.worker_has_workspace_context(org_id, workspace_id) "
        "OR agency_os_private.worker_has_execution_context(org_id, workspace_id, NULL)))"
    )
    predicate = f"({human} OR {machine} OR {worker})"
    op.execute(
        "CREATE POLICY tenant_isolation ON public.operational_alerts "
        f"USING {predicate} WITH CHECK {predicate}"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.operational_alerts TO agency_os_app"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON TABLE public.operational_alerts TO agency_os_worker"
    )


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: operational alert history is durable "
        "operational evidence; use an approved forward migration."
    )
