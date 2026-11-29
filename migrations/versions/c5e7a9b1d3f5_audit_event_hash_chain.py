"""Create a private, database-enforced SHA-256 chain for audit events."""
from alembic import op

revision = "c5e7a9b1d3f5"
down_revision = "a0b1c2d3e4f5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("SET LOCAL statement_timeout = '5min'")
    op.execute("""
        CREATE TABLE agency_os_private.audit_event_chain (
            event_id varchar(36) PRIMARY KEY
                REFERENCES public.audit_events(id) ON DELETE RESTRICT,
            org_id varchar(36) NOT NULL
                REFERENCES public.organizations(id) ON DELETE RESTRICT,
            chain_sequence bigint NOT NULL CHECK (chain_sequence > 0),
            previous_hash bytea NOT NULL CHECK (octet_length(previous_hash) = 32),
            event_hash bytea NOT NULL CHECK (octet_length(event_hash) = 32),
            serialization_version smallint NOT NULL CHECK (serialization_version = 1),
            CONSTRAINT uq_audit_event_chain_org_sequence UNIQUE (org_id, chain_sequence)
        )
    """)
    op.execute("""
        CREATE TABLE agency_os_private.audit_event_chain_heads (
            org_id varchar(36) PRIMARY KEY
                REFERENCES public.organizations(id) ON DELETE RESTRICT,
            last_sequence bigint NOT NULL DEFAULT 0 CHECK (last_sequence >= 0),
            last_hash bytea NOT NULL CHECK (octet_length(last_hash) = 32),
            updated_at timestamptz NOT NULL DEFAULT pg_catalog.now()
        )
    """)
    # Bounded lock: inserts cannot slip between backfill and trigger cutover.
    op.execute("LOCK TABLE public.audit_events IN SHARE ROW EXCLUSIVE MODE")
    op.execute("""
        DO $backfill$
        DECLARE
            org_row record;
            event_row record;
            next_sequence bigint;
            prior_hash bytea;
            calculated_hash bytea;
        BEGIN
            FOR org_row IN
                SELECT DISTINCT org_id FROM public.audit_events ORDER BY org_id
            LOOP
                next_sequence := 0;
                prior_hash := pg_catalog.decode(repeat('00', 32), 'hex');
                FOR event_row IN
                    SELECT id, org_id, workspace_id, actor_user_id, event_type,
                           resource_type, resource_id, payload, created_at
                      FROM public.audit_events
                     WHERE org_id = org_row.org_id
                     ORDER BY created_at, id
                LOOP
                    next_sequence := next_sequence + 1;
                    calculated_hash := pg_catalog.sha256(pg_catalog.convert_to(
                        pg_catalog.jsonb_build_array(
                            1, event_row.org_id, next_sequence,
                            pg_catalog.encode(prior_hash, 'hex'), event_row.id,
                            event_row.workspace_id, event_row.actor_user_id,
                            event_row.event_type, event_row.resource_type,
                            event_row.resource_id, event_row.payload::jsonb,
                            pg_catalog.to_char(
                                event_row.created_at AT TIME ZONE 'UTC',
                                'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'
                            )
                        )::text, 'UTF8'
                    ));
                    INSERT INTO agency_os_private.audit_event_chain (
                        event_id, org_id, chain_sequence, previous_hash,
                        event_hash, serialization_version
                    ) VALUES (
                        event_row.id, event_row.org_id, next_sequence,
                        prior_hash, calculated_hash, 1
                    );
                    prior_hash := calculated_hash;
                END LOOP;
                IF next_sequence > 0 THEN
                    INSERT INTO agency_os_private.audit_event_chain_heads (
                        org_id, last_sequence, last_hash
                    ) VALUES (org_row.org_id, next_sequence, prior_hash);
                END IF;
            END LOOP;
        END
        $backfill$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.append_audit_event_chain()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, agency_os_private, public
        AS $function$
        DECLARE
            next_sequence bigint;
            prior_hash bytea;
            calculated_hash bytea;
        BEGIN
            INSERT INTO agency_os_private.audit_event_chain_heads (
                org_id, last_sequence, last_hash
            ) VALUES (
                NEW.org_id, 0, pg_catalog.decode(repeat('00', 32), 'hex')
            )
            ON CONFLICT (org_id) DO NOTHING;

            SELECT last_sequence, last_hash
              INTO next_sequence, prior_hash
              FROM agency_os_private.audit_event_chain_heads
             WHERE org_id = NEW.org_id
             FOR UPDATE;

            next_sequence := next_sequence + 1;
            calculated_hash := pg_catalog.sha256(pg_catalog.convert_to(
                pg_catalog.jsonb_build_array(
                    1, NEW.org_id, next_sequence,
                    pg_catalog.encode(prior_hash, 'hex'), NEW.id,
                    NEW.workspace_id, NEW.actor_user_id, NEW.event_type,
                    NEW.resource_type, NEW.resource_id, NEW.payload::jsonb,
                    pg_catalog.to_char(
                        NEW.created_at AT TIME ZONE 'UTC',
                        'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'
                    )
                )::text, 'UTF8'
            ));
            INSERT INTO agency_os_private.audit_event_chain (
                event_id, org_id, chain_sequence, previous_hash,
                event_hash, serialization_version
            ) VALUES (
                NEW.id, NEW.org_id, next_sequence, prior_hash,
                calculated_hash, 1
            );
            UPDATE agency_os_private.audit_event_chain_heads
               SET last_sequence = next_sequence,
                   last_hash = calculated_hash,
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
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        REVOKE ALL ON TABLE
            agency_os_private.audit_event_chain,
            agency_os_private.audit_event_chain_heads
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        CREATE TRIGGER audit_events_append_chain
        AFTER INSERT ON public.audit_events
        FOR EACH ROW
        EXECUTE FUNCTION agency_os_private.append_audit_event_chain()
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing the audit hash chain would discard "
        "tamper-evidence metadata and requires a reviewed recovery plan"
    )
