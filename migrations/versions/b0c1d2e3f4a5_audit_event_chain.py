"""Add a database-enforced, per-organization audit event hash chain.

The ledger is stored separately from audit_events so the existing append-only
trigger remains intact. Historical rows are backfilled under a bounded table
lock before the insert trigger is enabled.
"""
from alembic import op


revision = "b0c1d2e3f4a5"
down_revision = "a0b1c2d3e4f5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # Fail quickly rather than unexpectedly blocking new audit writes while
    # waiting for the migration lock. The transaction keeps the lock through
    # backfill and trigger installation.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("SET LOCAL statement_timeout = '15min'")
    op.execute("LOCK TABLE public.audit_events IN SHARE ROW EXCLUSIVE MODE")

    op.execute("""
        CREATE TABLE agency_os_private.audit_event_chain_heads (
            org_id text PRIMARY KEY
                REFERENCES public.organizations(id) ON DELETE RESTRICT,
            last_sequence bigint NOT NULL CHECK (last_sequence >= 0),
            last_hash bytea NOT NULL CHECK (octet_length(last_hash) = 32),
            updated_at timestamptz NOT NULL DEFAULT pg_catalog.now()
        )
    """)
    op.execute("""
        CREATE TABLE agency_os_private.audit_event_chain (
            org_id text NOT NULL
                REFERENCES public.organizations(id) ON DELETE RESTRICT,
            chain_sequence bigint NOT NULL CHECK (chain_sequence > 0),
            event_id text NOT NULL UNIQUE
                REFERENCES public.audit_events(id) ON DELETE RESTRICT,
            previous_hash bytea NOT NULL CHECK (octet_length(previous_hash) = 32),
            event_hash bytea NOT NULL CHECK (octet_length(event_hash) = 32),
            serialization_version smallint NOT NULL
                CHECK (serialization_version = 1),
            PRIMARY KEY (org_id, chain_sequence)
        )
    """)
    op.execute("""
        CREATE INDEX ix_audit_event_chain_org_event
            ON agency_os_private.audit_event_chain (org_id, event_id)
    """)

    # Canonical serialization v1: JSONB array, UTC timestamp with fixed
    # microsecond precision, and lowercase hex previous hash. JSONB provides
    # deterministic object-key ordering and normalized JSON serialization.
    op.execute("""
        CREATE FUNCTION agency_os_private.audit_event_digest(
            p_serialization_version smallint,
            p_org_id text,
            p_sequence bigint,
            p_previous_hash bytea,
            p_event_id text,
            p_workspace_id text,
            p_actor_user_id text,
            p_event_type text,
            p_resource_type text,
            p_resource_id text,
            p_payload json,
            p_created_at timestamptz
        ) RETURNS bytea
        LANGUAGE sql
        IMMUTABLE
        PARALLEL SAFE
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
            SELECT pg_catalog.sha256(
                pg_catalog.convert_to(
                    pg_catalog.jsonb_build_array(
                        p_serialization_version,
                        p_org_id,
                        p_sequence,
                        pg_catalog.encode(p_previous_hash, 'hex'),
                        p_event_id,
                        p_workspace_id,
                        p_actor_user_id,
                        p_event_type,
                        p_resource_type,
                        p_resource_id,
                        p_payload::jsonb,
                        pg_catalog.to_char(
                            p_created_at AT TIME ZONE 'UTC',
                            'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'
                        )
                    )::text,
                    'UTF8'
                )
            )
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.audit_event_digest(
            smallint, text, bigint, bytea, text, text, text, text, text, text, json, timestamptz
        ) OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION agency_os_private.audit_event_digest(
            smallint, text, bigint, bytea, text, text, text, text, text, text, json, timestamptz
        ) FROM PUBLIC
    """)

    # Backfill under the table lock in a deterministic per-org order. The
    # trigger is deliberately installed only after this block completes.
    op.execute("""
        DO $backfill$
        DECLARE
            event_row record;
            current_sequence bigint;
            current_hash bytea;
            next_sequence bigint;
            next_hash bytea;
            zero_hash bytea := pg_catalog.decode(pg_catalog.repeat('00', 32), 'hex');
        BEGIN
            FOR event_row IN
                SELECT id, org_id, workspace_id, actor_user_id, event_type,
                       resource_type, resource_id, payload, created_at
                  FROM public.audit_events
                 ORDER BY org_id, created_at, id
            LOOP
                INSERT INTO agency_os_private.audit_event_chain_heads
                    (org_id, last_sequence, last_hash)
                VALUES (event_row.org_id, 0, zero_hash)
                ON CONFLICT (org_id) DO NOTHING;

                SELECT last_sequence, last_hash
                  INTO current_sequence, current_hash
                  FROM agency_os_private.audit_event_chain_heads
                 WHERE org_id = event_row.org_id
                 FOR UPDATE;

                next_sequence := current_sequence + 1;
                next_hash := agency_os_private.audit_event_digest(
                    1, event_row.org_id, next_sequence, current_hash,
                    event_row.id, event_row.workspace_id, event_row.actor_user_id,
                    event_row.event_type, event_row.resource_type, event_row.resource_id,
                    event_row.payload, event_row.created_at
                );

                INSERT INTO agency_os_private.audit_event_chain (
                    org_id, chain_sequence, event_id, previous_hash,
                    event_hash, serialization_version
                ) VALUES (
                    event_row.org_id, next_sequence, event_row.id, current_hash,
                    next_hash, 1
                );

                UPDATE agency_os_private.audit_event_chain_heads
                   SET last_sequence = next_sequence,
                       last_hash = next_hash,
                       updated_at = pg_catalog.now()
                 WHERE org_id = event_row.org_id;
            END LOOP;
        END
        $backfill$
    """)

    op.execute("""
        CREATE FUNCTION agency_os_private.append_audit_event_chain()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            current_sequence bigint;
            current_hash bytea;
            next_sequence bigint;
            next_hash bytea;
            zero_hash bytea := pg_catalog.decode(pg_catalog.repeat('00', 32), 'hex');
        BEGIN
            INSERT INTO agency_os_private.audit_event_chain_heads
                (org_id, last_sequence, last_hash)
            VALUES (NEW.org_id, 0, zero_hash)
            ON CONFLICT (org_id) DO NOTHING;

            SELECT last_sequence, last_hash
              INTO current_sequence, current_hash
              FROM agency_os_private.audit_event_chain_heads
             WHERE org_id = NEW.org_id
             FOR UPDATE;

            next_sequence := current_sequence + 1;
            next_hash := agency_os_private.audit_event_digest(
                1, NEW.org_id, next_sequence, current_hash,
                NEW.id, NEW.workspace_id, NEW.actor_user_id,
                NEW.event_type, NEW.resource_type, NEW.resource_id,
                NEW.payload, NEW.created_at
            );

            INSERT INTO agency_os_private.audit_event_chain (
                org_id, chain_sequence, event_id, previous_hash,
                event_hash, serialization_version
            ) VALUES (
                NEW.org_id, next_sequence, NEW.id, current_hash,
                next_hash, 1
            );

            UPDATE agency_os_private.audit_event_chain_heads
               SET last_sequence = next_sequence,
                   last_hash = next_hash,
                   updated_at = pg_catalog.now()
             WHERE org_id = NEW.org_id;

            RETURN NEW;
        END
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.append_audit_event_chain()
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION agency_os_private.append_audit_event_chain()
        FROM PUBLIC
    """)
    op.execute("""
        REVOKE ALL ON TABLE
            agency_os_private.audit_event_chain,
            agency_os_private.audit_event_chain_heads
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        CREATE TRIGGER audit_events_chain_append
        AFTER INSERT ON public.audit_events
        FOR EACH ROW
        EXECUTE FUNCTION agency_os_private.append_audit_event_chain()
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing the audit event chain would "
        "discard tamper-detection evidence"
    )
