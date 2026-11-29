"""Disambiguate the checkpoint claim RPC conflict target.

The RETURNS TABLE output parameter named event_id shadows the unqualified
column reference in ON CONFLICT (event_id) on PostgreSQL. Naming the primary
key constraint removes the ambiguity without changing claim semantics.
"""
from alembic import op


revision = "q4b2c3d4e5f6"
down_revision = "p3a1b2c3d4e5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
CREATE OR REPLACE FUNCTION agency_os_checkpoint.claim_audit_checkpoint(
            p_worker_id text, p_token_hash bytea, p_lease_seconds integer
        )
        RETURNS TABLE (
            event_id text, org_id text, chain_sequence bigint,
            lease_generation integer, lease_expires_at timestamptz
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            selected_event public.outbox_events%ROWTYPE;
            sequence_text text;
            requested_sequence bigint;
            issued_generation integer;
            lease_deadline timestamptz;
        BEGIN
            IF session_user <> 'agency_os_checkpoint_worker' THEN
                RAISE EXCEPTION 'checkpoint worker identity required'
                    USING ERRCODE = '42501';
            END IF;
            IF p_worker_id IS NULL OR length(btrim(p_worker_id)) NOT BETWEEN 1 AND 160
               OR p_token_hash IS NULL OR octet_length(p_token_hash) <> 32
               OR p_lease_seconds IS NULL OR p_lease_seconds NOT BETWEEN 15 AND 300 THEN
                RAISE EXCEPTION 'invalid audit checkpoint claim request'
                    USING ERRCODE = '22023';
            END IF;

            UPDATE public.outbox_events AS exhausted
               SET status = 'dead_letter',
                   claimed_by = NULL,
                   lease_expires_at = NULL,
                   last_error = 'CheckpointDeliveryError: delivery attempts exhausted'
             WHERE exhausted.event_type = 'security.audit_checkpoint.requested'
               AND exhausted.schema_version = 1
               AND exhausted.workspace_id IS NULL
               AND exhausted.status IN ('pending', 'processing')
               AND exhausted.attempts >= exhausted.max_attempts
               AND (
                   (exhausted.status = 'pending'
                    AND exhausted.available_at <= clock_timestamp())
                   OR
                   (exhausted.status = 'processing'
                    AND exhausted.lease_expires_at IS NOT NULL
                    AND exhausted.lease_expires_at <= clock_timestamp())
               );

            SELECT candidate.*
              INTO selected_event
              FROM public.outbox_events AS candidate
             WHERE candidate.event_type = 'security.audit_checkpoint.requested'
               AND candidate.schema_version = 1
               AND candidate.aggregate_type = 'audit_chain'
               AND candidate.workspace_id IS NULL
               AND candidate.status IN ('pending', 'processing')
               AND candidate.attempts < candidate.max_attempts
               AND (
                   (candidate.status = 'pending'
                    AND candidate.available_at <= clock_timestamp())
                   OR
                   (candidate.status = 'processing'
                    AND candidate.lease_expires_at IS NOT NULL
                    AND candidate.lease_expires_at <= clock_timestamp())
               )
             ORDER BY candidate.available_at, candidate.created_at, candidate.id
             LIMIT 1
             FOR UPDATE OF candidate SKIP LOCKED;

            IF NOT FOUND THEN
                RETURN;
            END IF;

            IF pg_catalog.jsonb_typeof(selected_event.payload::jsonb) <> 'object'
               OR selected_event.aggregate_id <> selected_event.org_id
               OR selected_event.payload::jsonb ->> 'organization_id'
                    IS DISTINCT FROM selected_event.org_id THEN
                UPDATE public.outbox_events
                   SET status = 'dead_letter', claimed_by = NULL,
                       lease_expires_at = NULL,
                       last_error = 'CheckpointDeliveryError: invalid event contract'
                 WHERE id = selected_event.id;
                RETURN;
            END IF;

            sequence_text := selected_event.payload::jsonb ->> 'chain_sequence';
            IF sequence_text IS NULL OR length(sequence_text) > 19
               OR sequence_text !~ '^[1-9][0-9]*$' THEN
                UPDATE public.outbox_events
                   SET status = 'dead_letter', claimed_by = NULL,
                       lease_expires_at = NULL,
                       last_error = 'CheckpointDeliveryError: invalid chain sequence'
                 WHERE id = selected_event.id;
                RETURN;
            END IF;
            IF sequence_text::numeric > 9223372036854775807 THEN
                UPDATE public.outbox_events
                   SET status = 'dead_letter', claimed_by = NULL,
                       lease_expires_at = NULL,
                       last_error = 'CheckpointDeliveryError: invalid chain sequence'
                 WHERE id = selected_event.id;
                RETURN;
            END IF;
            requested_sequence := sequence_text::bigint;

            IF selected_event.idempotency_key <>
                'audit-checkpoint' || chr(58) || 'v1' || chr(58) ||
                selected_event.org_id || chr(58) ||
                requested_sequence::text || chr(58) || '1'
               OR NOT EXISTS (
                    SELECT 1
                      FROM agency_os_private.audit_event_chain AS chain
                     WHERE chain.org_id = selected_event.org_id
                       AND chain.chain_sequence = requested_sequence
               ) THEN
                UPDATE public.outbox_events
                   SET status = 'dead_letter', claimed_by = NULL,
                       lease_expires_at = NULL,
                       last_error = 'CheckpointDeliveryError: checkpoint chain prefix missing'
                 WHERE id = selected_event.id;
                RETURN;
            END IF;

            lease_deadline := clock_timestamp()
                + pg_catalog.make_interval(secs => p_lease_seconds);

            INSERT INTO agency_os_private.audit_checkpoint_capabilities AS existing (
                event_id, org_id, chain_sequence, worker_id, token_hash,
                lease_generation, expires_at, invalidated_at, completed_at,
                created_at, updated_at
            ) VALUES (
                selected_event.id, selected_event.org_id, requested_sequence,
                p_worker_id, p_token_hash, 1, lease_deadline, NULL, NULL,
                clock_timestamp(), clock_timestamp()
            )
            ON CONFLICT ON CONSTRAINT audit_checkpoint_capabilities_pkey DO UPDATE SET
                org_id = EXCLUDED.org_id,
                chain_sequence = EXCLUDED.chain_sequence,
                worker_id = EXCLUDED.worker_id,
                token_hash = EXCLUDED.token_hash,
                lease_generation = existing.lease_generation + 1,
                expires_at = EXCLUDED.expires_at,
                invalidated_at = NULL,
                completed_at = NULL,
                updated_at = clock_timestamp()
            RETURNING existing.lease_generation INTO issued_generation;

            UPDATE public.outbox_events
               SET status = 'processing',
                   attempts = attempts + 1,
                   claimed_by = p_worker_id,
                   lease_expires_at = lease_deadline,
                   last_error = NULL
             WHERE id = selected_event.id;

            RETURN QUERY
            SELECT selected_event.id::text, selected_event.org_id::text,
                   requested_sequence, issued_generation, lease_deadline;
        END
        $function$
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        raise RuntimeError(
            "Unsafe downgrade refused: it would restore the ambiguous "
            "audit checkpoint claim RPC."
        )
