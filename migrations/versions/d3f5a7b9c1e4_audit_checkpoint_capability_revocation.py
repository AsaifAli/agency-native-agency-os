"""Invalidate checkpoint capabilities on every outbox lease exit."""

from alembic import op


revision = "d3f5a7b9c1e4"
down_revision = "c3e5f7a9b1d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION
            agency_os_private.invalidate_audit_checkpoint_capability_on_outbox_transition()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        BEGIN
            IF NEW.event_type = 'security.audit_checkpoint.requested'
               AND NEW.schema_version = 1
               AND NEW.status <> 'processing' THEN
                UPDATE agency_os_private.audit_checkpoint_capabilities
                   SET invalidated_at = COALESCE(
                           invalidated_at, clock_timestamp()
                       ),
                       updated_at = clock_timestamp()
                 WHERE event_id = NEW.id
                   AND invalidated_at IS NULL;
            END IF;
            RETURN NEW;
        END
        $function$
    """)

    op.execute("""
        ALTER FUNCTION
            agency_os_private.invalidate_audit_checkpoint_capability_on_outbox_transition()
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.invalidate_audit_checkpoint_capability_on_outbox_transition()
        FROM PUBLIC, agency_os_app, agency_os_worker, agency_os_checkpoint_worker
    """)
    op.execute("""
        CREATE TRIGGER invalidate_audit_checkpoint_capability_on_outbox_transition
        AFTER UPDATE OF status ON public.outbox_events
        FOR EACH ROW
        WHEN (
            OLD.status IS DISTINCT FROM NEW.status
            AND NEW.event_type = 'security.audit_checkpoint.requested'
            AND NEW.schema_version = 1
            AND NEW.status <> 'processing'
        )
        EXECUTE FUNCTION
            agency_os_private.invalidate_audit_checkpoint_capability_on_outbox_transition()
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing automatic checkpoint capability "
        "invalidation could leave stale lease capabilities."
    )
