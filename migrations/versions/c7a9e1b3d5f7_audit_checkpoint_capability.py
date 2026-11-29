"""Add a narrowly scoped, event-bound capability API for audit checkpoints."""

from alembic import op

revision = "c7a9e1b3d5f7"
down_revision = "s7a9c1d3f5b7"
branch_labels = None
depends_on = None


FUNCTIONS = (
    "agency_os_private.claim_audit_checkpoint_event(text, integer, bytea)",
    "agency_os_private.renew_audit_checkpoint_event(bytea, bigint, integer)",
    "agency_os_private.read_audit_checkpoint_material(bytea, bigint)",
    "agency_os_private.complete_audit_checkpoint_event(bytea, bigint)",
    "agency_os_private.fail_audit_checkpoint_event(bytea, bigint, text, integer)",
)


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE TABLE agency_os_private.audit_checkpoint_capabilities (
            event_id varchar(36) PRIMARY KEY
                REFERENCES public.outbox_events(id) ON DELETE CASCADE,
            org_id varchar(36) NOT NULL
                REFERENCES public.organizations(id) ON DELETE RESTRICT,
            worker_id varchar(160) NOT NULL,
            token_hash bytea NOT NULL
                CHECK (octet_length(token_hash) = 32),
            lease_generation bigint NOT NULL DEFAULT 1
                CHECK (lease_generation > 0),
            lease_expires_at timestamptz NOT NULL,
            revoked_at timestamptz,
            updated_at timestamptz NOT NULL DEFAULT pg_catalog.now()
        )
    """)
    op.execute("""
        CREATE UNIQUE INDEX uq_audit_checkpoint_token_hash
            ON agency_os_private.audit_checkpoint_capabilities(token_hash)
    """)
    op.execute("""
        REVOKE ALL ON TABLE agency_os_private.audit_checkpoint_capabilities
            FROM PUBLIC, agency_os_app, agency_os_worker, agency_os_checkpoint_worker
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.claim_audit_checkpoint_event(
            p_worker_id text, p_lease_seconds integer, p_token_hash bytea
        ) RETURNS TABLE(
            event_id text, org_id text, chain_sequence bigint,
            lease_generation bigint, lease_expires_at timestamptz
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            selected_event record;
            next_generation bigint;
            expires_at timestamptz;
        BEGIN
            IF session_user <> 'agency_os_checkpoint_worker' THEN
                RAISE EXCEPTION 'checkpoint worker identity required' USING ERRCODE = '42501';
            END IF;
            IF p_worker_id IS NULL OR length(p_worker_id) < 1 OR length(p_worker_id) > 160
               OR p_worker_id !~ '^[A-Za-z0-9._:-]+$'
               OR p_lease_seconds IS NULL OR p_lease_seconds < 15 OR p_lease_seconds > 300
               OR p_token_hash IS NULL OR octet_length(p_token_hash) <> 32 THEN
                RAISE EXCEPTION 'invalid checkpoint claim arguments' USING ERRCODE = '22023';
            END IF;

            SELECT e.id, e.org_id, (e.payload->>'chain_sequence')::bigint AS sequence
              INTO selected_event
              FROM public.outbox_events AS e
             WHERE e.event_type = 'security.audit_checkpoint.requested'
               AND e.schema_version = 1
               AND e.workspace_id IS NULL
               AND e.status IN ('pending', 'processing')
               AND e.available_at <= pg_catalog.clock_timestamp()
               AND (e.lease_expires_at IS NULL OR e.lease_expires_at <= pg_catalog.clock_timestamp())
               AND e.attempts < e.max_attempts
               AND coalesce(e.payload->>'org_id', '') = e.org_id
               AND coalesce(e.payload->>'chain_sequence', '') ~ '^[1-9][0-9]*
               AND e.aggregate_type = 'audit_chain'
               AND e.aggregate_id = e.org_id
             ORDER BY e.created_at, e.id
             FOR UPDATE SKIP LOCKED
             LIMIT 1;

            IF NOT FOUND THEN
                RETURN;
            END IF;

            expires_at := pg_catalog.clock_timestamp()
                + pg_catalog.make_interval(secs => p_lease_seconds);

            UPDATE public.outbox_events
               SET status = 'processing',
                   attempts = attempts + 1,
                   claimed_by = p_worker_id,
                   lease_expires_at = expires_at
             WHERE id = selected_event.id;

            INSERT INTO agency_os_private.audit_checkpoint_capabilities AS current_cap (
                event_id, org_id, worker_id, token_hash,
                lease_generation, lease_expires_at, revoked_at, updated_at
            ) VALUES (
                selected_event.id, selected_event.org_id, p_worker_id,
                p_token_hash, 1, expires_at, NULL, pg_catalog.clock_timestamp()
            )
            ON CONFLICT (event_id) DO UPDATE
               SET worker_id = EXCLUDED.worker_id,
                   token_hash = EXCLUDED.token_hash,
                   lease_generation = current_cap.lease_generation + 1,
                   lease_expires_at = EXCLUDED.lease_expires_at,
                   revoked_at = NULL,
                   updated_at = pg_catalog.clock_timestamp()
             RETURNING current_cap.lease_generation
                  INTO next_generation;

            RETURN QUERY SELECT selected_event.id::text,
                                selected_event.org_id::text,
                                selected_event.sequence,
                                next_generation,
                                expires_at;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.renew_audit_checkpoint_event(
            p_token_hash bytea, p_generation bigint, p_lease_seconds integer
        ) RETURNS timestamptz
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            capability record;
            new_expiry timestamptz;
        BEGIN
            IF session_user <> 'agency_os_checkpoint_worker' THEN
                RAISE EXCEPTION 'checkpoint worker identity required' USING ERRCODE = '42501';
            END IF;
            IF p_token_hash IS NULL OR octet_length(p_token_hash) <> 32
               OR p_generation IS NULL OR p_generation < 1
               OR p_lease_seconds IS NULL OR p_lease_seconds < 15 OR p_lease_seconds > 300 THEN
                RAISE EXCEPTION 'invalid checkpoint renewal arguments' USING ERRCODE = '22023';
            END IF;

            SELECT * INTO capability
              FROM agency_os_private.audit_checkpoint_capabilities AS c
             WHERE c.token_hash = p_token_hash
               AND c.lease_generation = p_generation
               AND c.revoked_at IS NULL
               AND c.lease_expires_at > pg_catalog.clock_timestamp()
             FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint capability is expired or invalid' USING ERRCODE = '42501';
            END IF;

            new_expiry := pg_catalog.clock_timestamp()
                + pg_catalog.make_interval(secs => p_lease_seconds);
            UPDATE agency_os_private.audit_checkpoint_capabilities
               SET lease_expires_at = new_expiry,
                   updated_at = pg_catalog.clock_timestamp()
             WHERE event_id = capability.event_id;
            UPDATE public.outbox_events
               SET lease_expires_at = new_expiry
             WHERE id = capability.event_id
               AND status = 'processing'
               AND claimed_by = capability.worker_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint event lease no longer matches' USING ERRCODE = '42501';
            END IF;
            RETURN new_expiry;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.read_audit_checkpoint_material(
            p_token_hash bytea, p_generation bigint
        ) RETURNS TABLE(
            org_id text, chain_sequence bigint, chain_hash bytea
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            capability record;
        BEGIN
            IF session_user <> 'agency_os_checkpoint_worker' THEN
                RAISE EXCEPTION 'checkpoint worker identity required' USING ERRCODE = '42501';
            END IF;
            IF p_token_hash IS NULL OR octet_length(p_token_hash) <> 32
               OR p_generation IS NULL OR p_generation < 1 THEN
                RAISE EXCEPTION 'invalid checkpoint read arguments' USING ERRCODE = '22023';
            END IF;

            SELECT c.event_id, c.org_id, c.worker_id
              INTO capability
              FROM agency_os_private.audit_checkpoint_capabilities AS c
              JOIN public.outbox_events AS e ON e.id = c.event_id
             WHERE c.token_hash = p_token_hash
               AND c.lease_generation = p_generation
               AND c.revoked_at IS NULL
               AND c.lease_expires_at > pg_catalog.clock_timestamp()
               AND e.status = 'processing'
               AND e.claimed_by = c.worker_id
               AND e.lease_expires_at > pg_catalog.clock_timestamp();
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint capability is expired or invalid' USING ERRCODE = '42501';
            END IF;

            RETURN QUERY
            SELECT h.org_id::text, h.last_sequence, h.last_hash
              FROM agency_os_private.audit_event_chain_heads AS h
             WHERE h.org_id = capability.org_id;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.complete_audit_checkpoint_event(
            p_token_hash bytea, p_generation bigint
        ) RETURNS void
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            capability record;
        BEGIN
            IF session_user <> 'agency_os_checkpoint_worker' THEN
                RAISE EXCEPTION 'checkpoint worker identity required' USING ERRCODE = '42501';
            END IF;
            SELECT * INTO capability
              FROM agency_os_private.audit_checkpoint_capabilities AS c
             WHERE c.token_hash = p_token_hash
               AND c.lease_generation = p_generation
               AND c.revoked_at IS NULL
               AND c.lease_expires_at > pg_catalog.clock_timestamp()
             FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint capability is expired or invalid' USING ERRCODE = '42501';
            END IF;

            UPDATE public.outbox_events
               SET status = 'published',
                   published_at = pg_catalog.clock_timestamp(),
                   claimed_by = NULL,
                   lease_expires_at = NULL,
                   last_error = NULL
             WHERE id = capability.event_id
               AND status = 'processing'
               AND claimed_by = capability.worker_id
               AND lease_expires_at > pg_catalog.clock_timestamp();
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint event lease no longer matches' USING ERRCODE = '42501';
            END IF;

            UPDATE agency_os_private.audit_checkpoint_capabilities
               SET revoked_at = pg_catalog.clock_timestamp(),
                   updated_at = pg_catalog.clock_timestamp()
             WHERE event_id = capability.event_id;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.fail_audit_checkpoint_event(
            p_token_hash bytea, p_generation bigint,
            p_error_code text, p_retry_seconds integer
        ) RETURNS text
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            capability record;
            final_status text;
        BEGIN
            IF session_user <> 'agency_os_checkpoint_worker' THEN
                RAISE EXCEPTION 'checkpoint worker identity required' USING ERRCODE = '42501';
            END IF;
            IF p_error_code IS NULL OR p_error_code !~ '^[A-Z0-9_]{1,64}
                RAISE EXCEPTION 'invalid checkpoint failure arguments' USING ERRCODE = '22023';
            END IF;

            SELECT * INTO capability
              FROM agency_os_private.audit_checkpoint_capabilities AS c
             WHERE c.token_hash = p_token_hash
               AND c.lease_generation = p_generation
               AND c.revoked_at IS NULL
               AND c.lease_expires_at > pg_catalog.clock_timestamp()
             FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint capability is expired or invalid' USING ERRCODE = '42501';
            END IF;

            UPDATE public.outbox_events
               SET status = CASE WHEN attempts >= max_attempts
                                 THEN 'dead_letter' ELSE 'pending' END,
                   available_at = pg_catalog.clock_timestamp()
                       + pg_catalog.make_interval(secs => p_retry_seconds),
                   claimed_by = NULL,
                   lease_expires_at = NULL,
                   last_error = p_error_code
             WHERE id = capability.event_id
               AND status = 'processing'
               AND claimed_by = capability.worker_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint event lease no longer matches' USING ERRCODE = '42501';
            END IF;

            SELECT status INTO final_status
              FROM public.outbox_events WHERE id = capability.event_id;
            UPDATE agency_os_private.audit_checkpoint_capabilities
               SET revoked_at = pg_catalog.clock_timestamp(),
                   updated_at = pg_catalog.clock_timestamp()
             WHERE event_id = capability.event_id;
            RETURN final_status;
        END
        $function$
    """)

    for function in FUNCTIONS:
        op.execute(f"ALTER FUNCTION {function} OWNER TO agency_os_migrator")
        op.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC, agency_os_app, agency_os_worker")
    op.execute("GRANT USAGE ON SCHEMA agency_os_private TO agency_os_checkpoint_worker")
    for function in FUNCTIONS:
        op.execute(f"GRANT EXECUTE ON FUNCTION {function} TO agency_os_checkpoint_worker")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing checkpoint capability fencing "
        "could strand leased outbox events or invalidate audit checkpoint evidence"
    )

               AND (length(e.payload->>'chain_sequence') < 19
                    OR (length(e.payload->>'chain_sequence') = 19
                        AND e.payload->>'chain_sequence' <= '9223372036854775807'))
               AND e.aggregate_type = 'audit_chain'
               AND e.aggregate_id = e.org_id
             ORDER BY e.created_at, e.id
             FOR UPDATE SKIP LOCKED
             LIMIT 1;

            IF NOT FOUND THEN
                RETURN;
            END IF;

            expires_at := pg_catalog.clock_timestamp()
                + pg_catalog.make_interval(secs => p_lease_seconds);

            UPDATE public.outbox_events
               SET status = 'processing',
                   attempts = attempts + 1,
                   claimed_by = p_worker_id,
                   lease_expires_at = expires_at
             WHERE id = selected_event.id;

            INSERT INTO agency_os_private.audit_checkpoint_capabilities AS current_cap (
                event_id, org_id, worker_id, token_hash,
                lease_generation, lease_expires_at, revoked_at, updated_at
            ) VALUES (
                selected_event.id, selected_event.org_id, p_worker_id,
                p_token_hash, 1, expires_at, NULL, pg_catalog.clock_timestamp()
            )
            ON CONFLICT (event_id) DO UPDATE
               SET worker_id = EXCLUDED.worker_id,
                   token_hash = EXCLUDED.token_hash,
                   lease_generation = current_cap.lease_generation + 1,
                   lease_expires_at = EXCLUDED.lease_expires_at,
                   revoked_at = NULL,
                   updated_at = pg_catalog.clock_timestamp()
             RETURNING agency_os_private.audit_checkpoint_capabilities.lease_generation
                  INTO next_generation;

            RETURN QUERY SELECT selected_event.id::text,
                                selected_event.org_id::text,
                                selected_event.sequence,
                                next_generation,
                                expires_at;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.renew_audit_checkpoint_event(
            p_token_hash bytea, p_generation bigint, p_lease_seconds integer
        ) RETURNS timestamptz
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            capability record;
            new_expiry timestamptz;
        BEGIN
            IF session_user <> 'agency_os_checkpoint_worker' THEN
                RAISE EXCEPTION 'checkpoint worker identity required' USING ERRCODE = '42501';
            END IF;
            IF p_token_hash IS NULL OR octet_length(p_token_hash) <> 32
               OR p_generation < 1 OR p_lease_seconds < 15 OR p_lease_seconds > 300 THEN
                RAISE EXCEPTION 'invalid checkpoint renewal arguments' USING ERRCODE = '22023';
            END IF;

            SELECT * INTO capability
              FROM agency_os_private.audit_checkpoint_capabilities AS c
             WHERE c.token_hash = p_token_hash
               AND c.lease_generation = p_generation
               AND c.revoked_at IS NULL
               AND c.lease_expires_at > pg_catalog.clock_timestamp()
             FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint capability is expired or invalid' USING ERRCODE = '42501';
            END IF;

            new_expiry := pg_catalog.clock_timestamp()
                + pg_catalog.make_interval(secs => p_lease_seconds);
            UPDATE agency_os_private.audit_checkpoint_capabilities
               SET lease_expires_at = new_expiry,
                   updated_at = pg_catalog.clock_timestamp()
             WHERE event_id = capability.event_id;
            UPDATE public.outbox_events
               SET lease_expires_at = new_expiry
             WHERE id = capability.event_id
               AND status = 'processing'
               AND claimed_by = capability.worker_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint event lease no longer matches' USING ERRCODE = '42501';
            END IF;
            RETURN new_expiry;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.read_audit_checkpoint_material(
            p_token_hash bytea, p_generation bigint
        ) RETURNS TABLE(
            org_id text, chain_sequence bigint, chain_hash bytea
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            capability record;
        BEGIN
            IF session_user <> 'agency_os_checkpoint_worker' THEN
                RAISE EXCEPTION 'checkpoint worker identity required' USING ERRCODE = '42501';
            END IF;
            IF p_token_hash IS NULL OR octet_length(p_token_hash) <> 32
               OR p_generation < 1 THEN
                RAISE EXCEPTION 'invalid checkpoint read arguments' USING ERRCODE = '22023';
            END IF;

            SELECT c.event_id, c.org_id, c.worker_id
              INTO capability
              FROM agency_os_private.audit_checkpoint_capabilities AS c
              JOIN public.outbox_events AS e ON e.id = c.event_id
             WHERE c.token_hash = p_token_hash
               AND c.lease_generation = p_generation
               AND c.revoked_at IS NULL
               AND c.lease_expires_at > pg_catalog.clock_timestamp()
               AND e.status = 'processing'
               AND e.claimed_by = c.worker_id
               AND e.lease_expires_at > pg_catalog.clock_timestamp();
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint capability is expired or invalid' USING ERRCODE = '42501';
            END IF;

            RETURN QUERY
            SELECT h.org_id::text, h.last_sequence, h.last_hash
              FROM agency_os_private.audit_event_chain_heads AS h
             WHERE h.org_id = capability.org_id;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.complete_audit_checkpoint_event(
            p_token_hash bytea, p_generation bigint
        ) RETURNS void
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            capability record;
        BEGIN
            IF session_user <> 'agency_os_checkpoint_worker' THEN
                RAISE EXCEPTION 'checkpoint worker identity required' USING ERRCODE = '42501';
            END IF;
            SELECT * INTO capability
              FROM agency_os_private.audit_checkpoint_capabilities AS c
             WHERE c.token_hash = p_token_hash
               AND c.lease_generation = p_generation
               AND c.revoked_at IS NULL
               AND c.lease_expires_at > pg_catalog.clock_timestamp()
             FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint capability is expired or invalid' USING ERRCODE = '42501';
            END IF;

            UPDATE public.outbox_events
               SET status = 'published',
                   published_at = pg_catalog.clock_timestamp(),
                   claimed_by = NULL,
                   lease_expires_at = NULL,
                   last_error = NULL
             WHERE id = capability.event_id
               AND status = 'processing'
               AND claimed_by = capability.worker_id
               AND lease_expires_at > pg_catalog.clock_timestamp();
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint event lease no longer matches' USING ERRCODE = '42501';
            END IF;

            UPDATE agency_os_private.audit_checkpoint_capabilities
               SET revoked_at = pg_catalog.clock_timestamp(),
                   updated_at = pg_catalog.clock_timestamp()
             WHERE event_id = capability.event_id;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.fail_audit_checkpoint_event(
            p_token_hash bytea, p_generation bigint,
            p_error_code text, p_retry_seconds integer
        ) RETURNS text
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            capability record;
            final_status text;
        BEGIN
            IF session_user <> 'agency_os_checkpoint_worker' THEN
                RAISE EXCEPTION 'checkpoint worker identity required' USING ERRCODE = '42501';
            END IF;
            IF p_error_code IS NULL OR p_error_code !~ '^[A-Z0-9_]{1,64}$'
               OR p_retry_seconds < 1 OR p_retry_seconds > 3600 THEN
                RAISE EXCEPTION 'invalid checkpoint failure arguments' USING ERRCODE = '22023';
            END IF;

            SELECT * INTO capability
              FROM agency_os_private.audit_checkpoint_capabilities AS c
             WHERE c.token_hash = p_token_hash
               AND c.lease_generation = p_generation
               AND c.revoked_at IS NULL
               AND c.lease_expires_at > pg_catalog.clock_timestamp()
             FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint capability is expired or invalid' USING ERRCODE = '42501';
            END IF;

            UPDATE public.outbox_events
               SET status = CASE WHEN attempts >= max_attempts
                                 THEN 'dead_letter' ELSE 'pending' END,
                   available_at = pg_catalog.clock_timestamp()
                       + pg_catalog.make_interval(secs => p_retry_seconds),
                   claimed_by = NULL,
                   lease_expires_at = NULL,
                   last_error = p_error_code
             WHERE id = capability.event_id
               AND status = 'processing'
               AND claimed_by = capability.worker_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint event lease no longer matches' USING ERRCODE = '42501';
            END IF;

            SELECT status INTO final_status
              FROM public.outbox_events WHERE id = capability.event_id;
            UPDATE agency_os_private.audit_checkpoint_capabilities
               SET revoked_at = pg_catalog.clock_timestamp(),
                   updated_at = pg_catalog.clock_timestamp()
             WHERE event_id = capability.event_id;
            RETURN final_status;
        END
        $function$
    """)

    for function in FUNCTIONS:
        op.execute(f"ALTER FUNCTION {function} OWNER TO agency_os_migrator")
        op.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC, agency_os_app, agency_os_worker")
    op.execute("GRANT USAGE ON SCHEMA agency_os_private TO agency_os_checkpoint_worker")
    for function in FUNCTIONS:
        op.execute(f"GRANT EXECUTE ON FUNCTION {function} TO agency_os_checkpoint_worker")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing checkpoint capability fencing "
        "could strand leased outbox events or invalidate audit checkpoint evidence"
    )

               OR p_generation IS NULL OR p_generation < 1
               OR p_retry_seconds IS NULL OR p_retry_seconds < 1 OR p_retry_seconds > 3600 THEN
                RAISE EXCEPTION 'invalid checkpoint failure arguments' USING ERRCODE = '22023';
            END IF;

            SELECT * INTO capability
              FROM agency_os_private.audit_checkpoint_capabilities AS c
             WHERE c.token_hash = p_token_hash
               AND c.lease_generation = p_generation
               AND c.revoked_at IS NULL
               AND c.lease_expires_at > pg_catalog.clock_timestamp()
             FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint capability is expired or invalid' USING ERRCODE = '42501';
            END IF;

            UPDATE public.outbox_events
               SET status = CASE WHEN attempts >= max_attempts
                                 THEN 'dead_letter' ELSE 'pending' END,
                   available_at = pg_catalog.clock_timestamp()
                       + pg_catalog.make_interval(secs => p_retry_seconds),
                   claimed_by = NULL,
                   lease_expires_at = NULL,
                   last_error = p_error_code
             WHERE id = capability.event_id
               AND status = 'processing'
               AND claimed_by = capability.worker_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint event lease no longer matches' USING ERRCODE = '42501';
            END IF;

            SELECT status INTO final_status
              FROM public.outbox_events WHERE id = capability.event_id;
            UPDATE agency_os_private.audit_checkpoint_capabilities
               SET revoked_at = pg_catalog.clock_timestamp(),
                   updated_at = pg_catalog.clock_timestamp()
             WHERE event_id = capability.event_id;
            RETURN final_status;
        END
        $function$
    """)

    for function in FUNCTIONS:
        op.execute(f"ALTER FUNCTION {function} OWNER TO agency_os_migrator")
        op.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC, agency_os_app, agency_os_worker")
    op.execute("GRANT USAGE ON SCHEMA agency_os_private TO agency_os_checkpoint_worker")
    for function in FUNCTIONS:
        op.execute(f"GRANT EXECUTE ON FUNCTION {function} TO agency_os_checkpoint_worker")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing checkpoint capability fencing "
        "could strand leased outbox events or invalidate audit checkpoint evidence"
    )

               AND (length(e.payload->>'chain_sequence') < 19
                    OR (length(e.payload->>'chain_sequence') = 19
                        AND e.payload->>'chain_sequence' <= '9223372036854775807'))
               AND e.aggregate_type = 'audit_chain'
               AND e.aggregate_id = e.org_id
             ORDER BY e.created_at, e.id
             FOR UPDATE SKIP LOCKED
             LIMIT 1;

            IF NOT FOUND THEN
                RETURN;
            END IF;

            expires_at := pg_catalog.clock_timestamp()
                + pg_catalog.make_interval(secs => p_lease_seconds);

            UPDATE public.outbox_events
               SET status = 'processing',
                   attempts = attempts + 1,
                   claimed_by = p_worker_id,
                   lease_expires_at = expires_at
             WHERE id = selected_event.id;

            INSERT INTO agency_os_private.audit_checkpoint_capabilities AS current_cap (
                event_id, org_id, worker_id, token_hash,
                lease_generation, lease_expires_at, revoked_at, updated_at
            ) VALUES (
                selected_event.id, selected_event.org_id, p_worker_id,
                p_token_hash, 1, expires_at, NULL, pg_catalog.clock_timestamp()
            )
            ON CONFLICT (event_id) DO UPDATE
               SET worker_id = EXCLUDED.worker_id,
                   token_hash = EXCLUDED.token_hash,
                   lease_generation = current_cap.lease_generation + 1,
                   lease_expires_at = EXCLUDED.lease_expires_at,
                   revoked_at = NULL,
                   updated_at = pg_catalog.clock_timestamp()
             RETURNING agency_os_private.audit_checkpoint_capabilities.lease_generation
                  INTO next_generation;

            RETURN QUERY SELECT selected_event.id::text,
                                selected_event.org_id::text,
                                selected_event.sequence,
                                next_generation,
                                expires_at;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.renew_audit_checkpoint_event(
            p_token_hash bytea, p_generation bigint, p_lease_seconds integer
        ) RETURNS timestamptz
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            capability record;
            new_expiry timestamptz;
        BEGIN
            IF session_user <> 'agency_os_checkpoint_worker' THEN
                RAISE EXCEPTION 'checkpoint worker identity required' USING ERRCODE = '42501';
            END IF;
            IF p_token_hash IS NULL OR octet_length(p_token_hash) <> 32
               OR p_generation < 1 OR p_lease_seconds < 15 OR p_lease_seconds > 300 THEN
                RAISE EXCEPTION 'invalid checkpoint renewal arguments' USING ERRCODE = '22023';
            END IF;

            SELECT * INTO capability
              FROM agency_os_private.audit_checkpoint_capabilities AS c
             WHERE c.token_hash = p_token_hash
               AND c.lease_generation = p_generation
               AND c.revoked_at IS NULL
               AND c.lease_expires_at > pg_catalog.clock_timestamp()
             FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint capability is expired or invalid' USING ERRCODE = '42501';
            END IF;

            new_expiry := pg_catalog.clock_timestamp()
                + pg_catalog.make_interval(secs => p_lease_seconds);
            UPDATE agency_os_private.audit_checkpoint_capabilities
               SET lease_expires_at = new_expiry,
                   updated_at = pg_catalog.clock_timestamp()
             WHERE event_id = capability.event_id;
            UPDATE public.outbox_events
               SET lease_expires_at = new_expiry
             WHERE id = capability.event_id
               AND status = 'processing'
               AND claimed_by = capability.worker_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint event lease no longer matches' USING ERRCODE = '42501';
            END IF;
            RETURN new_expiry;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.read_audit_checkpoint_material(
            p_token_hash bytea, p_generation bigint
        ) RETURNS TABLE(
            org_id text, chain_sequence bigint, chain_hash bytea
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            capability record;
        BEGIN
            IF session_user <> 'agency_os_checkpoint_worker' THEN
                RAISE EXCEPTION 'checkpoint worker identity required' USING ERRCODE = '42501';
            END IF;
            IF p_token_hash IS NULL OR octet_length(p_token_hash) <> 32
               OR p_generation < 1 THEN
                RAISE EXCEPTION 'invalid checkpoint read arguments' USING ERRCODE = '22023';
            END IF;

            SELECT c.event_id, c.org_id, c.worker_id
              INTO capability
              FROM agency_os_private.audit_checkpoint_capabilities AS c
              JOIN public.outbox_events AS e ON e.id = c.event_id
             WHERE c.token_hash = p_token_hash
               AND c.lease_generation = p_generation
               AND c.revoked_at IS NULL
               AND c.lease_expires_at > pg_catalog.clock_timestamp()
               AND e.status = 'processing'
               AND e.claimed_by = c.worker_id
               AND e.lease_expires_at > pg_catalog.clock_timestamp();
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint capability is expired or invalid' USING ERRCODE = '42501';
            END IF;

            RETURN QUERY
            SELECT h.org_id::text, h.last_sequence, h.last_hash
              FROM agency_os_private.audit_event_chain_heads AS h
             WHERE h.org_id = capability.org_id;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.complete_audit_checkpoint_event(
            p_token_hash bytea, p_generation bigint
        ) RETURNS void
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            capability record;
        BEGIN
            IF session_user <> 'agency_os_checkpoint_worker' THEN
                RAISE EXCEPTION 'checkpoint worker identity required' USING ERRCODE = '42501';
            END IF;
            SELECT * INTO capability
              FROM agency_os_private.audit_checkpoint_capabilities AS c
             WHERE c.token_hash = p_token_hash
               AND c.lease_generation = p_generation
               AND c.revoked_at IS NULL
               AND c.lease_expires_at > pg_catalog.clock_timestamp()
             FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint capability is expired or invalid' USING ERRCODE = '42501';
            END IF;

            UPDATE public.outbox_events
               SET status = 'published',
                   published_at = pg_catalog.clock_timestamp(),
                   claimed_by = NULL,
                   lease_expires_at = NULL,
                   last_error = NULL
             WHERE id = capability.event_id
               AND status = 'processing'
               AND claimed_by = capability.worker_id
               AND lease_expires_at > pg_catalog.clock_timestamp();
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint event lease no longer matches' USING ERRCODE = '42501';
            END IF;

            UPDATE agency_os_private.audit_checkpoint_capabilities
               SET revoked_at = pg_catalog.clock_timestamp(),
                   updated_at = pg_catalog.clock_timestamp()
             WHERE event_id = capability.event_id;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.fail_audit_checkpoint_event(
            p_token_hash bytea, p_generation bigint,
            p_error_code text, p_retry_seconds integer
        ) RETURNS text
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            capability record;
            final_status text;
        BEGIN
            IF session_user <> 'agency_os_checkpoint_worker' THEN
                RAISE EXCEPTION 'checkpoint worker identity required' USING ERRCODE = '42501';
            END IF;
            IF p_error_code IS NULL OR p_error_code !~ '^[A-Z0-9_]{1,64}$'
               OR p_retry_seconds < 1 OR p_retry_seconds > 3600 THEN
                RAISE EXCEPTION 'invalid checkpoint failure arguments' USING ERRCODE = '22023';
            END IF;

            SELECT * INTO capability
              FROM agency_os_private.audit_checkpoint_capabilities AS c
             WHERE c.token_hash = p_token_hash
               AND c.lease_generation = p_generation
               AND c.revoked_at IS NULL
               AND c.lease_expires_at > pg_catalog.clock_timestamp()
             FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint capability is expired or invalid' USING ERRCODE = '42501';
            END IF;

            UPDATE public.outbox_events
               SET status = CASE WHEN attempts >= max_attempts
                                 THEN 'dead_letter' ELSE 'pending' END,
                   available_at = pg_catalog.clock_timestamp()
                       + pg_catalog.make_interval(secs => p_retry_seconds),
                   claimed_by = NULL,
                   lease_expires_at = NULL,
                   last_error = p_error_code
             WHERE id = capability.event_id
               AND status = 'processing'
               AND claimed_by = capability.worker_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint event lease no longer matches' USING ERRCODE = '42501';
            END IF;

            SELECT status INTO final_status
              FROM public.outbox_events WHERE id = capability.event_id;
            UPDATE agency_os_private.audit_checkpoint_capabilities
               SET revoked_at = pg_catalog.clock_timestamp(),
                   updated_at = pg_catalog.clock_timestamp()
             WHERE event_id = capability.event_id;
            RETURN final_status;
        END
        $function$
    """)

    for function in FUNCTIONS:
        op.execute(f"ALTER FUNCTION {function} OWNER TO agency_os_migrator")
        op.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC, agency_os_app, agency_os_worker")
    op.execute("GRANT USAGE ON SCHEMA agency_os_private TO agency_os_checkpoint_worker")
    for function in FUNCTIONS:
        op.execute(f"GRANT EXECUTE ON FUNCTION {function} TO agency_os_checkpoint_worker")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing checkpoint capability fencing "
        "could strand leased outbox events or invalidate audit checkpoint evidence"
    )
