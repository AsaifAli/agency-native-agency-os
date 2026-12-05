"""Fence worker alert writes away from founder acknowledgement fields."""

from alembic import op

revision = "a4d5e6f7a8b9"
down_revision = "a3c4d5e6f7a8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.guard_worker_alert_acknowledgement()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            IF session_user = 'agency_os_worker' THEN
                IF TG_OP = 'INSERT' THEN
                    IF NEW.status <> 'active'
                       OR NEW.acknowledged_by_user_id IS NOT NULL
                       OR NEW.acknowledged_at IS NOT NULL
                       OR NEW.resolved_at IS NOT NULL THEN
                        RAISE EXCEPTION 'worker cannot create acknowledged or resolved alerts'
                            USING ERRCODE = '42501';
                    END IF;
                ELSE
                    IF NEW.status = 'acknowledged'
                       OR NEW.acknowledged_by_user_id IS DISTINCT FROM OLD.acknowledged_by_user_id
                       OR NEW.acknowledged_at IS DISTINCT FROM OLD.acknowledged_at THEN
                        RAISE EXCEPTION 'worker cannot acknowledge alerts'
                            USING ERRCODE = '42501';
                    END IF;
                END IF;
            END IF;
            RETURN NEW;
        END
        $function$
    """)
    op.execute("""
        CREATE TRIGGER operational_alert_worker_ack_guard
        BEFORE INSERT OR UPDATE ON public.operational_alerts
        FOR EACH ROW
        EXECUTE FUNCTION agency_os_private.guard_worker_alert_acknowledgement()
    """)
    op.execute(
        "REVOKE INSERT ON TABLE public.operational_alerts FROM agency_os_worker"
    )
    op.execute(
        "GRANT INSERT (id, org_id, workspace_id, source, alert_key, severity, status, "
        "facts, occurrence_count, first_observed_at, last_observed_at, "
        "acknowledged_by_user_id, acknowledged_at, resolved_at, created_at, updated_at) "
        "ON TABLE public.operational_alerts TO agency_os_worker"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing the worker acknowledgement guard "
        "would allow a workspace worker to forge founder acknowledgement."
    )
