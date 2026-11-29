"""Restrict worker alert writes and enforce acknowledgement evidence."""

from alembic import op
import sqlalchemy as sa

revision = "a2b3c4d5e6f7"
down_revision = "a1b2c3d4e5f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("operational_alerts") as batch_op:
        batch_op.create_check_constraint(
            "ck_operational_alert_acknowledgement_evidence",
            "status != 'acknowledged' OR "
            "(acknowledged_by_user_id IS NOT NULL AND acknowledged_at IS NOT NULL)",
        )
        batch_op.create_check_constraint(
            "ck_operational_alert_resolution_timestamp",
            "(status = 'resolved' AND resolved_at IS NOT NULL) OR "
            "(status IN ('active','acknowledged') AND resolved_at IS NULL)",
        )

    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute(
        "REVOKE INSERT, UPDATE ON TABLE public.operational_alerts FROM agency_os_worker"
    )
    op.execute(
        "GRANT INSERT (id, org_id, workspace_id, source, alert_key, severity, status, "
        "facts, occurrence_count, first_observed_at, last_observed_at, created_at, updated_at) "
        "ON TABLE public.operational_alerts TO agency_os_worker"
    )
    op.execute(
        "GRANT UPDATE (severity, status, facts, occurrence_count, first_observed_at, "
        "last_observed_at, resolved_at, updated_at) "
        "ON TABLE public.operational_alerts TO agency_os_worker"
    )


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: reverting alert evidence and worker column "
        "privileges would weaken the operational security boundary."
    )
