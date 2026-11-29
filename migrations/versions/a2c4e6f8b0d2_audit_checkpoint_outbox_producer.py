"""Enqueue organization-scoped audit checkpoint requests atomically with chain appends.

Requests are emitted every 100 audit events per organization. Existing chain
heads receive one initial request during the migration cutover. The event is
organization-scoped (workspace_id NULL) and intentionally excluded from the
ordinary workspace outbox dispatcher.
"""
from alembic import op


revision = "a2c4e6f8b0d2"
down_revision = "a1b3c5d7e9f0"
branch_labels = None
depends_on = None

CHECKPOINT_INTERVAL = 100


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE agency_os_private.audit_event_chain IN SHARE ROW EXCLUSIVE MODE")

    # Establish a baseline request for every existing organization with a
    # non-empty chain before enabling the periodic insert trigger.
    op.get_bind().exec_driver_sql("""
        INSERT INTO public.outbox_events (
            id, org_id, workspace_id, event_type, schema_version,
            aggregate_type, aggregate_id, idempotency_key, payload,
            status, attempts, max_attempts, available_at, created_at
        )
        SELECT
            pg_catalog.gen_random_uuid()::text,
            head.org_id,
            NULL,
            'security.audit_checkpoint.requested',
            1,
            'audit_chain',
            head.org_id,
            'audit-checkpoint:v1:' || head.org_id || ':' ||
                head.last_sequence::text || chr(58) || '1',
            pg_catalog.jsonb_build_object(
                'organization_id', head.org_id,
                'chain_sequence', head.last_sequence
            )::json,
            'pending',
            0,
            8,
            pg_catalog.clock_timestamp(),
            pg_catalog.clock_timestamp()
        FROM agency_os_private.audit_event_chain_heads AS head
        WHERE head.last_sequence > 0
        ON CONFLICT (idempotency_key) DO NOTHING
    """)

    op.get_bind().exec_driver_sql("""
        CREATE OR REPLACE FUNCTION agency_os_private.enqueue_audit_checkpoint_request()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        BEGIN
            IF mod(NEW.chain_sequence, 100) <> 0 THEN
                RETURN NEW;
            END IF;

            INSERT INTO public.outbox_events (
                id, org_id, workspace_id, event_type, schema_version,
                aggregate_type, aggregate_id, idempotency_key, payload,
                status, attempts, max_attempts, available_at, created_at
            ) VALUES (
                pg_catalog.gen_random_uuid()::text,
                NEW.org_id,
                NULL,
                'security.audit_checkpoint.requested',
                1,
                'audit_chain',
                NEW.org_id,
                'audit-checkpoint:v1:' || NEW.org_id || ':' ||
                    NEW.chain_sequence::text || chr(58) || '1',
                pg_catalog.jsonb_build_object(
                    'organization_id', NEW.org_id,
                    'chain_sequence', NEW.chain_sequence
                )::json,
                'pending',
                0,
                8,
                pg_catalog.clock_timestamp(),
                pg_catalog.clock_timestamp()
            )
            ON CONFLICT (idempotency_key) DO NOTHING;

            RETURN NEW;
        END
        $function$
    """)

    op.execute("""
        ALTER FUNCTION agency_os_private.enqueue_audit_checkpoint_request()
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION agency_os_private.enqueue_audit_checkpoint_request()
        FROM PUBLIC, agency_os_app, agency_os_worker, agency_os_checkpoint_worker
    """)
    op.execute("""
        CREATE TRIGGER audit_chain_checkpoint_request
        AFTER INSERT ON agency_os_private.audit_event_chain
        FOR EACH ROW
        EXECUTE FUNCTION agency_os_private.enqueue_audit_checkpoint_request()
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing checkpoint request production could "
        "strand or erase durable organization-level audit checkpoint work."
    )
