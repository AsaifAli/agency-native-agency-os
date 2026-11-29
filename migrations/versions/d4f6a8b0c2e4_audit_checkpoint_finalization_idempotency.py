"""Make checkpoint finalization acknowledgements idempotent after lost responses."""

from alembic import op


revision = "d4f6a8b0c2e4"
down_revision = "c3e5f7a9b1d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

        op.execute("""
            CREATE OR REPLACE FUNCTION agency_os_checkpoint.complete_audit_checkpoint(
                p_event_id text, p_token_hash bytea, p_worker_id text,
                p_lease_generation integer
            )
            RETURNS boolean
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog, public, agency_os_private
            AS $function$
            DECLARE
                changed integer;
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
                    RAISE EXCEPTION 'invalid audit checkpoint completion request'
                        USING ERRCODE = '22023';
                END IF;
    
                -- A retry after a committed acknowledgement but lost response is safe.
                PERFORM 1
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
                   AND event.status = 'published'
                   AND capability.token_hash = p_token_hash
                   AND capability.worker_id = p_worker_id
                   AND capability.lease_generation = p_lease_generation
                   AND capability.invalidated_at IS NOT NULL
                   AND capability.completed_at IS NOT NULL
                 FOR UPDATE OF event;
                IF FOUND THEN
                    RETURN true;
                END IF;
    
                PERFORM 1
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
                   AND capability.expires_at > clock_timestamp()
                 FOR UPDATE OF event;
    
                IF NOT FOUND THEN
                    RETURN false;
                END IF;
    
                UPDATE agency_os_private.audit_checkpoint_capabilities
                   SET invalidated_at = clock_timestamp(),
                       completed_at = clock_timestamp(),
                       updated_at = clock_timestamp()
                 WHERE event_id = p_event_id
                   AND token_hash = p_token_hash
                   AND worker_id = p_worker_id
                   AND lease_generation = p_lease_generation
                   AND invalidated_at IS NULL
                   AND completed_at IS NULL
                   AND expires_at > clock_timestamp();
                GET DIAGNOSTICS changed = ROW_COUNT;
                IF changed <> 1 THEN
                    RETURN false;
                END IF;
    
                UPDATE public.outbox_events
                   SET status = 'published',
                       published_at = clock_timestamp(),
                       claimed_by = NULL,
                       lease_expires_at = NULL,
                       last_error = NULL
                 WHERE id = p_event_id
                   AND event_type = 'security.audit_checkpoint.requested'
                   AND schema_version = 1
                   AND workspace_id IS NULL
                   AND status = 'processing'
                   AND claimed_by = p_worker_id
                   AND lease_expires_at > clock_timestamp();
                GET DIAGNOSTICS changed = ROW_COUNT;
                IF changed <> 1 THEN
                    RAISE EXCEPTION 'checkpoint completion lost its event lease'
                        USING ERRCODE = '40001';
                END IF;
    
                RETURN true;
            END
            $function$
        """)

        op.execute("""
            CREATE OR REPLACE FUNCTION agency_os_checkpoint.fail_audit_checkpoint(
                p_event_id text, p_token_hash bytea, p_worker_id text,
                p_lease_generation integer, p_error_code text,
                p_base_retry_seconds integer, p_max_retry_seconds integer
            )
            RETURNS text
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog, public, agency_os_private
            AS $function$
            DECLARE
                selected_event public.outbox_events%ROWTYPE;
                changed integer;
                retry_delay integer;
                retry_index integer := 1;
                final_status text;
            BEGIN
                IF session_user <> 'agency_os_checkpoint_worker' THEN
                    RAISE EXCEPTION 'checkpoint worker identity required'
                        USING ERRCODE = '42501';
                END IF;
                IF p_event_id IS NULL OR p_token_hash IS NULL
                   OR octet_length(p_token_hash) <> 32
                   OR p_worker_id IS NULL
                   OR length(btrim(p_worker_id)) NOT BETWEEN 1 AND 160
                   OR p_lease_generation IS NULL OR p_lease_generation < 1
                   OR p_error_code IS NULL
                   OR p_error_code !~ '^[A-Za-z0-9_.-]{1,80}$'
                   OR p_base_retry_seconds IS NULL
                   OR p_base_retry_seconds NOT BETWEEN 1 AND 3600
                   OR p_max_retry_seconds IS NULL
                   OR p_max_retry_seconds < p_base_retry_seconds
                   OR p_max_retry_seconds > 86400 THEN
                    RAISE EXCEPTION 'invalid audit checkpoint failure request'
                        USING ERRCODE = '22023';
                END IF;
    
                -- Return the already-persisted result when the previous failure
                -- transaction committed but its response was lost. A reclaimed event
                -- has a new token/generation and cannot match this capability.
                SELECT event.status
                  INTO final_status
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
                   AND event.status IN ('pending', 'dead_letter')
                   AND event.last_error = 'CheckpointDeliveryError: ' || p_error_code
                   AND capability.token_hash = p_token_hash
                   AND capability.worker_id = p_worker_id
                   AND capability.lease_generation = p_lease_generation
                   AND capability.invalidated_at IS NOT NULL
                   AND capability.completed_at IS NULL
                 FOR UPDATE OF event;
                IF FOUND THEN
                    RETURN final_status;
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
                   AND capability.expires_at > clock_timestamp()
                 FOR UPDATE OF event;
    
                IF NOT FOUND THEN
                    RETURN NULL;
                END IF;
    
                UPDATE agency_os_private.audit_checkpoint_capabilities
                   SET invalidated_at = clock_timestamp(),
                       updated_at = clock_timestamp()
                 WHERE event_id = p_event_id
                   AND token_hash = p_token_hash
                   AND worker_id = p_worker_id
                   AND lease_generation = p_lease_generation
                   AND invalidated_at IS NULL
                   AND completed_at IS NULL
                   AND expires_at > clock_timestamp();
                GET DIAGNOSTICS changed = ROW_COUNT;
                IF changed <> 1 THEN
                    RETURN NULL;
                END IF;
    
                IF selected_event.attempts >= selected_event.max_attempts THEN
                    final_status := 'dead_letter';
                    UPDATE public.outbox_events
                       SET status = 'dead_letter',
                           claimed_by = NULL,
                           lease_expires_at = NULL,
                           last_error = 'CheckpointDeliveryError: ' || p_error_code
                     WHERE id = p_event_id
                       AND status = 'processing'
                       AND claimed_by = p_worker_id
                       AND lease_expires_at > clock_timestamp();
                ELSE
                    retry_delay := p_base_retry_seconds;
                    WHILE retry_index < selected_event.attempts
                          AND retry_delay < p_max_retry_seconds LOOP
                        retry_delay := LEAST(retry_delay * 2, p_max_retry_seconds);
                        retry_index := retry_index + 1;
                    END LOOP;
                    final_status := 'pending';
                    UPDATE public.outbox_events
                       SET status = 'pending',
                           available_at = clock_timestamp()
                               + pg_catalog.make_interval(secs => retry_delay),
                           claimed_by = NULL,
                           lease_expires_at = NULL,
                           last_error = 'CheckpointDeliveryError: ' || p_error_code
                     WHERE id = p_event_id
                       AND status = 'processing'
                       AND claimed_by = p_worker_id
                       AND lease_expires_at > clock_timestamp();
                END IF;
                GET DIAGNOSTICS changed = ROW_COUNT;
                IF changed <> 1 THEN
                    RAISE EXCEPTION 'checkpoint failure lost its event lease'
                        USING ERRCODE = '40001';
                END IF;
    
                RETURN final_status;
            END
            $function$
        """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: checkpoint finalization retry semantics "
        "must not be rolled back while organization-scoped work may be active."
    )
