"""Verify a checkpoint prefix through the isolated event capability."""

from alembic import op


revision = "e5a7c9d1f3b5"
down_revision = "d4f6a8b0c2e4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_checkpoint.verify_audit_checkpoint_snapshot(
            p_event_id text, p_token_hash bytea, p_worker_id text,
            p_lease_generation integer
        )
        RETURNS TABLE (
            org_id text,
            event_created_at timestamptz,
            checkpoint_sequence bigint,
            checkpoint_hash bytea,
            head_sequence bigint,
            head_hash bytea,
            serialization_version integer,
            chain_valid boolean
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            capability_row record;
            chain_row record;
            head_row record;
            expected_sequence bigint := 1;
            previous_hash bytea := pg_catalog.decode(pg_catalog.repeat('00', 32), 'hex');
            verified_head_sequence bigint := 0;
            verified_head_hash bytea := pg_catalog.decode(pg_catalog.repeat('00', 32), 'hex');
            checkpoint_prefix_hash bytea;
            checkpoint_serialization_version integer;
            requested_prefix_found boolean := false;
            recomputed_hash bytea;
            is_chain_valid boolean := true;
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
                RAISE EXCEPTION 'invalid audit checkpoint verification request'
                    USING ERRCODE = '22023';
            END IF;
            IF current_setting('transaction_isolation') NOT IN
               ('repeatable read', 'serializable') THEN
                RAISE EXCEPTION 'stable checkpoint snapshot isolation required'
                    USING ERRCODE = '25001';
            END IF;

            SELECT capability.org_id, capability.chain_sequence, event.created_at
              INTO capability_row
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
             ;

            -- The transaction uses REPEATABLE READ, so this capability check
            -- and chain scan share one MVCC snapshot. Do not row-lock the
            -- lease here: the independent heartbeat must remain able to renew
            -- while a large organization chain is being verified.
            IF NOT FOUND THEN
                RETURN;
            END IF;

            -- Recompute every chain entry against its source audit event without
            -- returning payloads or event metadata to the checkpoint process.
            FOR chain_row IN
                SELECT
                    chain.org_id AS chain_org_id,
                    chain.event_id AS chain_event_id,
                    chain.chain_sequence,
                    chain.previous_hash,
                    chain.event_hash,
                    chain.serialization_version,
                    audit.id AS stored_event_id,
                    audit.org_id AS event_org_id,
                    audit.workspace_id,
                    audit.actor_user_id,
                    audit.event_type,
                    audit.resource_type,
                    audit.resource_id,
                    audit.payload,
                    audit.created_at
                  FROM agency_os_private.audit_event_chain AS chain
                  FULL OUTER JOIN public.audit_events AS audit
                    ON chain.event_id = audit.id
                   AND chain.org_id = audit.org_id
                 WHERE chain.org_id = capability_row.org_id
                    OR audit.org_id = capability_row.org_id
                 ORDER BY chain.chain_sequence NULLS LAST,
                          audit.created_at NULLS LAST,
                          COALESCE(audit.id, chain.event_id)
            LOOP
                IF chain_row.chain_sequence IS NULL THEN
                    is_chain_valid := false;
                    CONTINUE;
                END IF;

                IF chain_row.chain_sequence <> expected_sequence
                   OR chain_row.previous_hash IS DISTINCT FROM previous_hash THEN
                    is_chain_valid := false;
                END IF;

                IF chain_row.stored_event_id IS NULL
                   OR chain_row.event_org_id IS DISTINCT FROM chain_row.chain_org_id
                   OR chain_row.serialization_version IS DISTINCT FROM 1 THEN
                    is_chain_valid := false;
                ELSE
                    recomputed_hash := pg_catalog.sha256(
                        pg_catalog.convert_to(
                            pg_catalog.jsonb_build_array(
                                chain_row.serialization_version,
                                chain_row.event_org_id,
                                chain_row.chain_sequence,
                                pg_catalog.encode(chain_row.previous_hash, 'hex'),
                                chain_row.stored_event_id,
                                chain_row.workspace_id,
                                chain_row.actor_user_id,
                                chain_row.event_type,
                                chain_row.resource_type,
                                chain_row.resource_id,
                                chain_row.payload::jsonb,
                                pg_catalog.to_char(
                                    chain_row.created_at AT TIME ZONE 'UTC',
                                    'YYYY-MM-DD"T"HH24'
                                    || chr(58) || 'MI'
                                    || chr(58) || 'SS.US"Z"'
                                )
                            )::text,
                            'UTF8'
                        )
                    );
                    IF recomputed_hash IS DISTINCT FROM chain_row.event_hash THEN
                        is_chain_valid := false;
                    END IF;
                END IF;

                previous_hash := chain_row.event_hash;
                verified_head_sequence := chain_row.chain_sequence;
                verified_head_hash := chain_row.event_hash;
                expected_sequence := chain_row.chain_sequence + 1;

                IF chain_row.chain_sequence = capability_row.chain_sequence THEN
                    requested_prefix_found := true;
                END IF;
                -- Coalesce stale requests to the authoritative latest chain head.
                checkpoint_prefix_hash := chain_row.event_hash;
                checkpoint_serialization_version := chain_row.serialization_version;
            END LOOP;

            SELECT head.last_sequence, head.last_hash
              INTO head_row
              FROM agency_os_private.audit_event_chain_heads AS head
             WHERE head.org_id = capability_row.org_id;

            IF NOT FOUND THEN
                is_chain_valid := false;
            ELSE
                IF head_row.last_sequence IS DISTINCT FROM verified_head_sequence
                   OR head_row.last_hash IS DISTINCT FROM verified_head_hash THEN
                    is_chain_valid := false;
                END IF;
            END IF;

            IF NOT requested_prefix_found
               OR verified_head_sequence < capability_row.chain_sequence
               OR checkpoint_prefix_hash IS NULL
               OR checkpoint_serialization_version IS DISTINCT FROM 1 THEN
                is_chain_valid := false;
            END IF;

            RETURN QUERY
            SELECT capability_row.org_id::text,
                   capability_row.created_at,
                   verified_head_sequence,
                   checkpoint_prefix_hash,
                   verified_head_sequence,
                   verified_head_hash,
                   checkpoint_serialization_version,
                   is_chain_valid;
        END
        $function$
    """)

    signature = (
        "verify_audit_checkpoint_snapshot(text, bytea, text, integer)"
    )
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
        "Unsafe downgrade refused: removing capability-bound checkpoint "
        "verification would leave checkpoint workers without a safe snapshot boundary."
    )
