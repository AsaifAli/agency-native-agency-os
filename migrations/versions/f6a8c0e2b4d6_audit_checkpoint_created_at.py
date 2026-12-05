"""Expose the stable creation timestamp through the checkpoint capability only."""

from alembic import op


revision = "f6a8c0e2b4d6"
down_revision = "e5a7c9d1f3b5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_checkpoint.read_audit_checkpoint_created_at(
            p_event_id text, p_token_hash bytea, p_worker_id text,
            p_lease_generation integer
        )
        RETURNS timestamptz
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            event_created_at timestamptz;
        BEGIN
            IF session_user <> 'agency_os_checkpoint_worker' THEN
                RAISE EXCEPTION 'checkpoint worker identity required'
                    USING ERRCODE = '42501';
            END IF;
            IF p_event_id IS NULL OR p_token_hash IS NULL
               OR octet_length(p_token_hash) <> 32
               OR p_worker_id IS NULL
               OR length(btrim(p_worker_id)) NOT BETWEEN 1 AND 160
               OR p_lease_generation IS NULL OR p_lease_generation < 1 THEN
                RAISE EXCEPTION 'invalid audit checkpoint timestamp request'
                    USING ERRCODE = '22023';
            END IF;

            SELECT event.created_at
              INTO event_created_at
              FROM public.outbox_events AS event
              JOIN agency_os_private.audit_checkpoint_capabilities AS capability
                ON capability.event_id = event.id
               AND capability.org_id = event.org_id
             WHERE event.id = p_event_id
               AND event.event_type = 'security.audit_checkpoint.requested'
               AND event.schema_version = 1
               AND event.aggregate_type = 'audit_chain'
               AND event.aggregate_id = capability.org_id
               AND event.workspace_id IS NULL
               AND event.status = 'processing'
               AND event.claimed_by = p_worker_id
               AND event.lease_expires_at > clock_timestamp()
               AND event.payload::jsonb ->> 'organization_id' = capability.org_id
               AND event.payload::jsonb ->> 'chain_sequence' =
                    capability.chain_sequence::text
               AND capability.token_hash = p_token_hash
               AND capability.worker_id = p_worker_id
               AND capability.lease_generation = p_lease_generation
               AND capability.invalidated_at IS NULL
               AND capability.completed_at IS NULL
               AND capability.expires_at > clock_timestamp();

            RETURN event_created_at;
        END
        $function$
    """)

    signature = "read_audit_checkpoint_created_at(text, bytea, text, integer)"
    op.execute(
        f"ALTER FUNCTION agency_os_checkpoint.{signature} OWNER TO agency_os_migrator"
    )
    op.execute(
        f"REVOKE ALL ON FUNCTION agency_os_checkpoint.{signature} "
        "FROM PUBLIC, agency_os_app, agency_os_worker, agency_os_checkpoint_worker"
    )
    op.execute(
        f"GRANT EXECUTE ON FUNCTION agency_os_checkpoint.{signature} "
        "TO agency_os_checkpoint_worker"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing the stable checkpoint timestamp "
        "would make recovery after ambiguous object writes non-deterministic."
    )
