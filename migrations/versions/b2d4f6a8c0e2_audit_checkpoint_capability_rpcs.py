"""Add isolated database capabilities for organization audit checkpoints."""
from alembic import op


revision = "b2d4f6a8c0e2"
down_revision = "a6c8e0f2b4d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("CREATE SCHEMA agency_os_checkpoint AUTHORIZATION agency_os_migrator")
    op.execute("""
        REVOKE ALL ON SCHEMA agency_os_checkpoint
        FROM PUBLIC, agency_os_app, agency_os_worker, agency_os_checkpoint_worker
    """)
    op.execute("""
        GRANT USAGE ON SCHEMA agency_os_checkpoint
        TO agency_os_checkpoint_worker
    """)

    op.execute("""
        CREATE TABLE agency_os_private.audit_checkpoint_capabilities (
            event_id varchar(36) PRIMARY KEY,
            org_id varchar(36) NOT NULL,
            chain_sequence bigint NOT NULL CHECK (chain_sequence > 0),
            worker_id varchar(160) NOT NULL,
            token_hash bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
            lease_generation integer NOT NULL CHECK (lease_generation > 0),
            expires_at timestamptz NOT NULL,
            invalidated_at timestamptz,
            completed_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
            updated_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
            CHECK (completed_at IS NULL OR invalidated_at IS NOT NULL)
        )
    """)
    op.execute("""
        CREATE INDEX audit_checkpoint_capabilities_live_idx
        ON agency_os_private.audit_checkpoint_capabilities
            (event_id, worker_id, lease_generation, expires_at)
        WHERE invalidated_at IS NULL AND completed_at IS NULL
    """)
    op.execute("""
        ALTER TABLE agency_os_private.audit_checkpoint_capabilities
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON TABLE agency_os_private.audit_checkpoint_capabilities
        FROM PUBLIC, agency_os_app, agency_os_worker, agency_os_checkpoint_worker
    """)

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
            ON CONFLICT (event_id) DO UPDATE SET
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

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_checkpoint.renew_audit_checkpoint(
            p_event_id text, p_token_hash bytea, p_worker_id text,
            p_lease_generation integer, p_lease_seconds integer
        )
        RETURNS boolean
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            selected_event public.outbox_events%ROWTYPE;
            lease_deadline timestamptz;
            renewed integer;
        BEGIN
            IF session_user <> 'agency_os_checkpoint_worker' THEN
                RAISE EXCEPTION 'checkpoint worker identity required'
                    USING ERRCODE = '42501';
            END IF;
            IF p_event_id IS NULL OR p_token_hash IS NULL
               OR octet_length(p_token_hash) <> 32
               OR p_worker_id IS NULL OR length(btrim(p_worker_id)) NOT BETWEEN 1 AND 160
               OR p_lease_generation IS NULL OR p_lease_generation < 1
               OR p_lease_seconds IS NULL OR p_lease_seconds NOT BETWEEN 15 AND 300 THEN
                RAISE EXCEPTION 'invalid audit checkpoint renewal request'
                    USING ERRCODE = '22023';
            END IF;

            SELECT event.*
              INTO selected_event
              FROM public.outbox_events AS event
              JOIN agency_os_private.audit_checkpoint_capabilities AS capability
                ON capability.event_id = event.id
               AND capability.org_id = event.org_id
             WHERE event.id = p_event_id
               AND event.event_type = 'security.audit_checkpoint.requested'
               AND event.schema_version = 1
               AND event.workspace_id IS NULL
               AND event.status = 'processing'
               AND event.claimed_by = p_worker_id
               AND event.lease_expires_at > clock_timestamp()
               AND capability.token_hash = p_token_hash
               AND capability.worker_id = p_worker_id
               AND capability.lease_generation = p_lease_generation
               AND capability.invalidated_at IS NULL
               AND capability.completed_at IS NULL
               AND capability.expires_at > clock_timestamp()
             FOR UPDATE OF event;

            IF NOT FOUND THEN
                RETURN false;
            END IF;

            lease_deadline := clock_timestamp()
                + pg_catalog.make_interval(secs => p_lease_seconds);

            UPDATE agency_os_private.audit_checkpoint_capabilities
               SET expires_at = lease_deadline, updated_at = clock_timestamp()
             WHERE event_id = p_event_id
               AND token_hash = p_token_hash
               AND worker_id = p_worker_id
               AND lease_generation = p_lease_generation
               AND invalidated_at IS NULL
               AND completed_at IS NULL
               AND expires_at > clock_timestamp();
            GET DIAGNOSTICS renewed = ROW_COUNT;
            IF renewed <> 1 THEN
                RETURN false;
            END IF;

            UPDATE public.outbox_events
               SET lease_expires_at = lease_deadline
             WHERE id = p_event_id
               AND status = 'processing'
               AND claimed_by = p_worker_id
               AND lease_expires_at > clock_timestamp();
            GET DIAGNOSTICS renewed = ROW_COUNT;

            IF renewed <> 1 THEN
                UPDATE agency_os_private.audit_checkpoint_capabilities
                   SET invalidated_at = clock_timestamp(),
                       updated_at = clock_timestamp()
                 WHERE event_id = p_event_id
                   AND lease_generation = p_lease_generation;
                RETURN false;
            END IF;
            RETURN true;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_checkpoint.read_audit_checkpoint_material(
            p_event_id text, p_token_hash bytea, p_worker_id text,
            p_lease_generation integer
        )
        RETURNS TABLE (
            org_id text, chain_sequence bigint, event_hash bytea,
            head_sequence bigint, head_hash bytea
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        BEGIN
            IF session_user <> 'agency_os_checkpoint_worker' THEN
                RAISE EXCEPTION 'checkpoint worker identity required'
                    USING ERRCODE = '42501';
            END IF;
            IF p_event_id IS NULL OR p_token_hash IS NULL
               OR octet_length(p_token_hash) <> 32
               OR p_worker_id IS NULL OR length(btrim(p_worker_id)) NOT BETWEEN 1 AND 160
               OR p_lease_generation IS NULL OR p_lease_generation < 1 THEN
                RAISE EXCEPTION 'invalid audit checkpoint material request'
                    USING ERRCODE = '22023';
            END IF;

            RETURN QUERY
            SELECT capability.org_id::text,
                   capability.chain_sequence,
                   chain.event_hash,
                   head.last_sequence,
                   head.last_hash
              FROM agency_os_private.audit_checkpoint_capabilities AS capability
              JOIN public.outbox_events AS event
                ON event.id = capability.event_id
               AND event.org_id = capability.org_id
              JOIN agency_os_private.audit_event_chain AS chain
                ON chain.org_id = capability.org_id
               AND chain.chain_sequence = capability.chain_sequence
              JOIN agency_os_private.audit_event_chain_heads AS head
                ON head.org_id = capability.org_id
             WHERE capability.event_id = p_event_id
               AND capability.token_hash = p_token_hash
               AND capability.worker_id = p_worker_id
               AND capability.lease_generation = p_lease_generation
               AND capability.invalidated_at IS NULL
               AND capability.completed_at IS NULL
               AND capability.expires_at > clock_timestamp()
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
               AND head.last_sequence >= capability.chain_sequence;
        END
        $function$
    """)

    signatures = (
        "claim_audit_checkpoint(text, bytea, integer)",
        "renew_audit_checkpoint(text, bytea, text, integer, integer)",
        "read_audit_checkpoint_material(text, bytea, text, integer)",
    )
    for signature in signatures:
        op.execute(
            f"ALTER FUNCTION agency_os_checkpoint.{signature} "
            "OWNER TO agency_os_migrator"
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
        "Unsafe downgrade refused: removing checkpoint lease capabilities "
        "could strand organization-scoped audit work or invalidate active leases."
    )
