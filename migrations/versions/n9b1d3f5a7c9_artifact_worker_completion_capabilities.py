"""Add lease-fenced artifact scan and deletion completion capabilities."""
from alembic import op


revision = "n9b1d3f5a7c9"
down_revision = "m8n0p2r4t6v8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.complete_artifact_scan(
            p_outbox_event_id text,
            p_attempt integer,
            p_scan_status text,
            p_scanner_name text,
            p_scanner_version text,
            p_object_version text,
            p_sha256 text,
            p_byte_size bigint
        )
        RETURNS boolean
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            active_worker_id text;
            delivery public.outbox_events%ROWTYPE;
            artifact public.artifacts%ROWTYPE;
            expected_key text;
        BEGIN
            IF session_user <> 'agency_os_worker'
               OR p_outbox_event_id IS NULL
               OR length(p_outbox_event_id) NOT BETWEEN 1 AND 36
               OR p_attempt IS NULL OR p_attempt < 1
               OR p_scan_status IS NULL OR p_scan_status NOT IN ('clean', 'infected')
               OR p_scanner_name IS NULL OR length(btrim(p_scanner_name)) NOT BETWEEN 1 AND 100
               OR p_scanner_name ~ '[[:cntrl:]]'
               OR p_scanner_version IS NULL OR length(btrim(p_scanner_version)) NOT BETWEEN 1 AND 100
               OR p_scanner_version ~ '[[:cntrl:]]'
               OR p_object_version IS NULL OR length(p_object_version) NOT BETWEEN 1 AND 256
               OR p_object_version ~ '[[:cntrl:]]'
               OR p_sha256 IS NULL OR p_sha256 !~ '^[a-f0-9]{64}$'
               OR p_byte_size IS NULL OR p_byte_size <= 0 THEN
                RAISE EXCEPTION 'invalid artifact scan completion request'
                    USING ERRCODE = '22023';
            END IF;

            SELECT ctx.worker_id
              INTO active_worker_id
              FROM agency_os_private.worker_workspace_transaction_context AS ctx
              JOIN agency_os_private.worker_workspace_capabilities AS cap
                ON cap.id = ctx.capability_id
             WHERE ctx.backend_pid = pg_backend_pid()
               AND ctx.transaction_id = txid_current()
               AND cap.invalidated_at IS NULL
               AND cap.expires_at > clock_timestamp()
               AND cap.worker_id = ctx.worker_id
               AND cap.org_id = ctx.org_id
               AND cap.workspace_id = ctx.workspace_id
               AND agency_os_private.worker_has_workspace_context(
                   ctx.org_id, ctx.workspace_id
               );

            IF NOT FOUND OR active_worker_id IS NULL THEN
                RAISE EXCEPTION 'active workspace maintenance capability required'
                    USING ERRCODE = '42501';
            END IF;

            SELECT event_row.*
              INTO delivery
              FROM public.outbox_events AS event_row
              JOIN agency_os_private.worker_workspace_transaction_context AS ctx
                ON ctx.backend_pid = pg_backend_pid()
               AND ctx.transaction_id = txid_current()
               AND ctx.org_id = event_row.org_id
               AND ctx.workspace_id = event_row.workspace_id
             WHERE event_row.id = p_outbox_event_id
               AND event_row.status = 'processing'
               AND event_row.claimed_by = active_worker_id
               AND event_row.attempts = p_attempt
               AND event_row.lease_expires_at > clock_timestamp()
               AND event_row.aggregate_type = 'artifact'
               AND event_row.event_type = 'artifact.scan.requested'
               AND event_row.schema_version = 1
             FOR UPDATE OF event_row;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'active artifact scan delivery lease required'
                    USING ERRCODE = '42501';
            END IF;

            IF delivery.payload ->> 'operation' IS DISTINCT FROM 'scan'
               OR delivery.payload ->> 'artifact_id' IS DISTINCT FROM delivery.aggregate_id
               OR delivery.payload ->> 'artifact_version' IS NULL THEN
                RAISE EXCEPTION 'artifact scan payload does not match its event'
                    USING ERRCODE = '23514';
            END IF;

            SELECT a.*
              INTO artifact
              FROM public.artifacts AS a
             WHERE a.id = delivery.aggregate_id
               AND a.org_id = delivery.org_id
               AND a.workspace_id = delivery.workspace_id
             FOR UPDATE;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'artifact is unavailable in the leased workspace'
                    USING ERRCODE = '42501';
            END IF;

            expected_key := format(
                '%s/%s/%s', artifact.org_id, artifact.workspace_id, artifact.id
            );

            IF artifact.scope_type <> 'workspace'
               OR artifact.scope_id <> artifact.workspace_id
               OR artifact.status <> 'scanning'
               OR delivery.payload ->> 'artifact_version'
                    IS DISTINCT FROM artifact.version::text
               OR artifact.object_key IS DISTINCT FROM expected_key
               OR artifact.object_version IS DISTINCT FROM p_object_version
               OR artifact.sha256 IS DISTINCT FROM p_sha256
               OR artifact.byte_size IS DISTINCT FROM p_byte_size THEN
                RAISE EXCEPTION 'artifact scan evidence or lifecycle version is stale'
                    USING ERRCODE = '40001';
            END IF;

            UPDATE public.artifacts
               SET status = CASE WHEN p_scan_status = 'clean' THEN 'available' ELSE 'rejected' END,
                   scan_result = p_scan_status,
                   scanner_name = btrim(p_scanner_name),
                   scanner_version = btrim(p_scanner_version),
                   scanner_sha256 = p_sha256,
                   scanner_byte_size = p_byte_size,
                   version = version + 1,
                   updated_at = clock_timestamp()
             WHERE id = artifact.id
               AND org_id = artifact.org_id
               AND workspace_id = artifact.workspace_id
               AND version = artifact.version;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'artifact scan completion lost its version fence'
                    USING ERRCODE = '40001';
            END IF;

            UPDATE public.outbox_events
               SET status = 'published',
                   published_at = clock_timestamp(),
                   claimed_by = NULL,
                   lease_expires_at = NULL,
                   last_error = NULL
             WHERE id = delivery.id
               AND status = 'processing'
               AND claimed_by = active_worker_id
               AND attempts = p_attempt
               AND lease_expires_at > clock_timestamp();

            IF NOT FOUND THEN
                RAISE EXCEPTION 'artifact scan completion lost its outbox lease'
                    USING ERRCODE = '40001';
            END IF;

            RETURN true;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.complete_artifact_delete(
            p_outbox_event_id text,
            p_attempt integer,
            p_object_version text,
            p_sha256 text,
            p_byte_size bigint
        )
        RETURNS boolean
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            active_worker_id text;
            delivery public.outbox_events%ROWTYPE;
            artifact public.artifacts%ROWTYPE;
            expected_key text;
        BEGIN
            IF session_user <> 'agency_os_worker'
               OR p_outbox_event_id IS NULL
               OR length(p_outbox_event_id) NOT BETWEEN 1 AND 36
               OR p_attempt IS NULL OR p_attempt < 1
               OR p_object_version IS NULL OR length(p_object_version) NOT BETWEEN 1 AND 256
               OR p_object_version ~ '[[:cntrl:]]'
               OR p_sha256 IS NULL OR p_sha256 !~ '^[a-f0-9]{64}               OR p_byte_size IS NULL OR p_byte_size <= 0 THEN
                RAISE EXCEPTION 'invalid artifact deletion completion request'
                    USING ERRCODE = '22023';
            END IF;

            SELECT ctx.worker_id
              INTO active_worker_id
              FROM agency_os_private.worker_workspace_transaction_context AS ctx
              JOIN agency_os_private.worker_workspace_capabilities AS cap
                ON cap.id = ctx.capability_id
             WHERE ctx.backend_pid = pg_backend_pid()
               AND ctx.transaction_id = txid_current()
               AND cap.invalidated_at IS NULL
               AND cap.expires_at > clock_timestamp()
               AND cap.worker_id = ctx.worker_id
               AND cap.org_id = ctx.org_id
               AND cap.workspace_id = ctx.workspace_id
               AND agency_os_private.worker_has_workspace_context(
                   ctx.org_id, ctx.workspace_id
               );

            IF NOT FOUND OR active_worker_id IS NULL THEN
                RAISE EXCEPTION 'active workspace maintenance capability required'
                    USING ERRCODE = '42501';
            END IF;

            SELECT event_row.*
              INTO delivery
              FROM public.outbox_events AS event_row
              JOIN agency_os_private.worker_workspace_transaction_context AS ctx
                ON ctx.backend_pid = pg_backend_pid()
               AND ctx.transaction_id = txid_current()
               AND ctx.org_id = event_row.org_id
               AND ctx.workspace_id = event_row.workspace_id
             WHERE event_row.id = p_outbox_event_id
               AND event_row.status = 'processing'
               AND event_row.claimed_by = active_worker_id
               AND event_row.attempts = p_attempt
               AND event_row.lease_expires_at > clock_timestamp()
               AND event_row.aggregate_type = 'artifact'
               AND event_row.event_type = 'artifact.delete.requested'
               AND event_row.schema_version = 1
             FOR UPDATE OF event_row;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'active artifact deletion delivery lease required'
                    USING ERRCODE = '42501';
            END IF;

            IF delivery.payload ->> 'operation' IS DISTINCT FROM 'delete'
               OR delivery.payload ->> 'artifact_id' IS DISTINCT FROM delivery.aggregate_id
               OR delivery.payload ->> 'artifact_version' IS NULL THEN
                RAISE EXCEPTION 'artifact deletion payload does not match its event'
                    USING ERRCODE = '23514';
            END IF;

            SELECT a.*
              INTO artifact
              FROM public.artifacts AS a
             WHERE a.id = delivery.aggregate_id
               AND a.org_id = delivery.org_id
               AND a.workspace_id = delivery.workspace_id
             FOR UPDATE;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'artifact is unavailable in the leased workspace'
                    USING ERRCODE = '42501';
            END IF;

            expected_key := format(
                '%s/%s/%s', artifact.org_id, artifact.workspace_id, artifact.id
            );

            IF artifact.scope_type <> 'workspace'
               OR artifact.scope_id <> artifact.workspace_id
               OR artifact.status <> 'deleting'
               OR artifact.legal_hold IS TRUE
               OR delivery.payload ->> 'artifact_version'
                    IS DISTINCT FROM artifact.version::text
               OR artifact.object_key IS DISTINCT FROM expected_key
               OR artifact.object_version IS DISTINCT FROM p_object_version
               OR artifact.sha256 IS DISTINCT FROM p_sha256
               OR artifact.byte_size IS DISTINCT FROM p_byte_size THEN
                RAISE EXCEPTION 'artifact deletion evidence or lifecycle version is stale'
                    USING ERRCODE = '40001';
            END IF;

            UPDATE public.artifacts
               SET status = 'deleted',
                   version = version + 1,
                   updated_at = clock_timestamp()
             WHERE id = artifact.id
               AND org_id = artifact.org_id
               AND workspace_id = artifact.workspace_id
               AND version = artifact.version;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'artifact deletion completion lost its version fence'
                    USING ERRCODE = '40001';
            END IF;

            UPDATE public.outbox_events
               SET status = 'published',
                   published_at = clock_timestamp(),
                   claimed_by = NULL,
                   lease_expires_at = NULL,
                   last_error = NULL
             WHERE id = delivery.id
               AND status = 'processing'
               AND claimed_by = active_worker_id
               AND attempts = p_attempt
               AND lease_expires_at > clock_timestamp();

            IF NOT FOUND THEN
                RAISE EXCEPTION 'artifact deletion completion lost its outbox lease'
                    USING ERRCODE = '40001';
            END IF;

            RETURN true;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.guard_artifact_delete_fence()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        BEGIN
            IF NEW.status IN ('deleting', 'deleted') AND NEW.legal_hold IS TRUE THEN
                RAISE EXCEPTION 'artifact legal hold prevents deletion'
                    USING ERRCODE = '23514';
            END IF;

            IF OLD.status = 'deleting'
               AND NEW.status NOT IN ('deleting', 'deleted') THEN
                RAISE EXCEPTION 'artifact deletion lifecycle cannot be reversed'
                    USING ERRCODE = '23514';
            END IF;

            IF OLD.status = 'deleted' AND NEW.status <> 'deleted' THEN
                RAISE EXCEPTION 'deleted artifact tombstones are immutable'
                    USING ERRCODE = '23514';
            END IF;

            IF OLD.status IN ('deleting', 'deleted') AND (
                NEW.org_id IS DISTINCT FROM OLD.org_id
                OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id
                OR NEW.scope_type IS DISTINCT FROM OLD.scope_type
                OR NEW.scope_id IS DISTINCT FROM OLD.scope_id
                OR NEW.storage_provider IS DISTINCT FROM OLD.storage_provider
                OR NEW.object_key IS DISTINCT FROM OLD.object_key
                OR NEW.original_filename IS DISTINCT FROM OLD.original_filename
                OR NEW.media_type IS DISTINCT FROM OLD.media_type
                OR NEW.byte_size IS DISTINCT FROM OLD.byte_size
                OR NEW.sha256 IS DISTINCT FROM OLD.sha256
                OR NEW.object_version IS DISTINCT FROM OLD.object_version
                OR NEW.classification IS DISTINCT FROM OLD.classification
                OR NEW.legal_hold IS DISTINCT FROM OLD.legal_hold
            ) THEN
                RAISE EXCEPTION 'artifact deletion identity and legal-hold metadata are immutable'
                    USING ERRCODE = '23514';
            END IF;

            RETURN NEW;
        END
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.guard_artifact_delete_fence()
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION agency_os_private.guard_artifact_delete_fence()
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        CREATE TRIGGER trg_artifacts_delete_fence
        BEFORE UPDATE ON public.artifacts
        FOR EACH ROW
        EXECUTE FUNCTION agency_os_private.guard_artifact_delete_fence()
    """)

    for signature in (
        "agency_os_private.complete_artifact_scan(text, integer, text, text, text, text, text, bigint)",
        "agency_os_private.complete_artifact_delete(text, integer, text, text, bigint)",
    ):
        op.execute(f"ALTER FUNCTION {signature} OWNER TO agency_os_migrator")
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC, agency_os_app")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO agency_os_worker")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing lease-fenced artifact completion "
        "capabilities would reopen lifecycle state transitions."
    )

               OR p_byte_size IS NULL OR p_byte_size <= 0 THEN
                RAISE EXCEPTION 'invalid artifact deletion completion request'
                    USING ERRCODE = '22023';
            END IF;

            SELECT ctx.worker_id
              INTO active_worker_id
              FROM agency_os_private.worker_workspace_transaction_context AS ctx
              JOIN agency_os_private.worker_workspace_capabilities AS cap
                ON cap.id = ctx.capability_id
             WHERE ctx.backend_pid = pg_backend_pid()
               AND ctx.transaction_id = txid_current()
               AND cap.invalidated_at IS NULL
               AND cap.expires_at > clock_timestamp()
               AND cap.worker_id = ctx.worker_id
               AND cap.org_id = ctx.org_id
               AND cap.workspace_id = ctx.workspace_id
               AND agency_os_private.worker_has_workspace_context(
                   ctx.org_id, ctx.workspace_id
               );

            IF NOT FOUND OR active_worker_id IS NULL THEN
                RAISE EXCEPTION 'active workspace maintenance capability required'
                    USING ERRCODE = '42501';
            END IF;

            SELECT event_row.*
              INTO delivery
              FROM public.outbox_events AS event_row
              JOIN agency_os_private.worker_workspace_transaction_context AS ctx
                ON ctx.backend_pid = pg_backend_pid()
               AND ctx.transaction_id = txid_current()
               AND ctx.org_id = event_row.org_id
               AND ctx.workspace_id = event_row.workspace_id
             WHERE event_row.id = p_outbox_event_id
               AND event_row.status = 'processing'
               AND event_row.claimed_by = active_worker_id
               AND event_row.attempts = p_attempt
               AND event_row.lease_expires_at > clock_timestamp()
               AND event_row.aggregate_type = 'artifact'
               AND event_row.event_type = 'artifact.delete.requested'
               AND event_row.schema_version = 1
             FOR UPDATE OF event_row;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'active artifact deletion delivery lease required'
                    USING ERRCODE = '42501';
            END IF;

            IF delivery.payload ->> 'operation' IS DISTINCT FROM 'delete'
               OR delivery.payload ->> 'artifact_id' IS DISTINCT FROM delivery.aggregate_id
               OR delivery.payload ->> 'artifact_version' IS NULL THEN
                RAISE EXCEPTION 'artifact deletion payload does not match its event'
                    USING ERRCODE = '23514';
            END IF;

            SELECT a.*
              INTO artifact
              FROM public.artifacts AS a
             WHERE a.id = delivery.aggregate_id
               AND a.org_id = delivery.org_id
               AND a.workspace_id = delivery.workspace_id
             FOR UPDATE;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'artifact is unavailable in the leased workspace'
                    USING ERRCODE = '42501';
            END IF;

            expected_key := format(
                '%s/%s/%s', artifact.org_id, artifact.workspace_id, artifact.id
            );

            IF artifact.scope_type <> 'workspace'
               OR artifact.scope_id <> artifact.workspace_id
               OR artifact.status <> 'deleting'
               OR artifact.legal_hold IS TRUE
               OR delivery.payload ->> 'artifact_version'
                    IS DISTINCT FROM artifact.version::text
               OR artifact.object_key IS DISTINCT FROM expected_key
               OR artifact.object_version IS DISTINCT FROM p_object_version
               OR artifact.sha256 IS DISTINCT FROM p_sha256
               OR artifact.byte_size IS DISTINCT FROM p_byte_size THEN
                RAISE EXCEPTION 'artifact deletion evidence or lifecycle version is stale'
                    USING ERRCODE = '40001';
            END IF;

            UPDATE public.artifacts
               SET status = 'deleted',
                   version = version + 1,
                   updated_at = clock_timestamp()
             WHERE id = artifact.id
               AND org_id = artifact.org_id
               AND workspace_id = artifact.workspace_id
               AND version = artifact.version;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'artifact deletion completion lost its version fence'
                    USING ERRCODE = '40001';
            END IF;

            UPDATE public.outbox_events
               SET status = 'published',
                   published_at = clock_timestamp(),
                   claimed_by = NULL,
                   lease_expires_at = NULL,
                   last_error = NULL
             WHERE id = delivery.id
               AND status = 'processing'
               AND claimed_by = active_worker_id
               AND attempts = p_attempt
               AND lease_expires_at > clock_timestamp();

            IF NOT FOUND THEN
                RAISE EXCEPTION 'artifact deletion completion lost its outbox lease'
                    USING ERRCODE = '40001';
            END IF;

            RETURN true;
        END
        $function$
    """)

    for signature in (
        "agency_os_private.complete_artifact_scan(text, integer, text, text, text, text, text, bigint)",
        "agency_os_private.complete_artifact_delete(text, integer, text, text, bigint)",
    ):
        op.execute(f"ALTER FUNCTION {signature} OWNER TO agency_os_migrator")
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC, agency_os_app")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO agency_os_worker")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing lease-fenced artifact completion "
        "capabilities would reopen lifecycle state transitions."
    )
