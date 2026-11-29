"""Expose artifact operation metadata through a lease-bound worker RPC.

The worker role never receives direct privileges on public.artifacts. This
function returns only the minimal metadata needed by a future provider adapter
and requires both the active workspace maintenance capability and the exact
claimed outbox delivery lease.
"""
from alembic import op


revision = "b0c1d2e3f4a5"
down_revision = "a4d5e6f7a8b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.read_artifact_operation_context(
            p_outbox_event_id text,
            p_attempt integer
        )
        RETURNS TABLE(
            org_id text,
            workspace_id text,
            artifact_id text,
            operation text,
            artifact_version integer,
            storage_provider text,
            object_key text,
            object_version text,
            sha256 text,
            byte_size bigint,
            media_type text,
            classification text,
            legal_hold boolean,
            artifact_status text
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            active_worker_id text;
            delivery public.outbox_events%ROWTYPE;
            artifact public.artifacts%ROWTYPE;
            operation_name text;
            expected_key text;
        BEGIN
            IF session_user <> 'agency_os_worker'
               OR p_outbox_event_id IS NULL
               OR length(p_outbox_event_id) NOT BETWEEN 1 AND 36
               OR p_attempt IS NULL OR p_attempt < 1 THEN
                RAISE EXCEPTION 'invalid artifact worker context request'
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

            SELECT event.*
            INTO delivery
            FROM public.outbox_events AS outbox_row
            JOIN agency_os_private.worker_workspace_transaction_context AS ctx
              ON ctx.backend_pid = pg_backend_pid()
             AND ctx.transaction_id = txid_current()
             AND ctx.org_id = outbox_row.org_id
             AND ctx.workspace_id = outbox_row.workspace_id
            WHERE outbox_row.id = p_outbox_event_id
              AND outbox_row.status = 'processing'
              AND outbox_row.claimed_by = active_worker_id
              AND outbox_row.attempts = p_attempt
              AND outbox_row.lease_expires_at IS NOT NULL
              AND event.lease_expires_at > clock_timestamp()
              AND outbox_row.aggregate_type = 'artifact'
              AND outbox_row.event_type IN (
                  'artifact.store.requested',
                  'artifact.scan.requested',
                  'artifact.delete.requested'
              )
              AND outbox_row.schema_version = 1
            FOR SHARE OF outbox_row;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'active artifact outbox delivery lease required'
                    USING ERRCODE = '42501';
            END IF;

            delivery := outbox_row;

            operation_name := CASE delivery.event_type
                WHEN 'artifact.store.requested' THEN 'store'
                WHEN 'artifact.scan.requested' THEN 'scan'
                WHEN 'artifact.delete.requested' THEN 'delete'
                ELSE NULL
            END;

            IF operation_name IS NULL
               OR delivery.payload ->> 'operation' IS DISTINCT FROM operation_name
               OR delivery.payload ->> 'artifact_id' IS DISTINCT FROM delivery.aggregate_id
               OR delivery.payload ->> 'artifact_version' IS NULL THEN
                RAISE EXCEPTION 'artifact outbox payload does not match its event'
                    USING ERRCODE = '23514';
            END IF;

            SELECT a.*
            INTO artifact
            FROM public.artifacts AS a
            WHERE a.id = delivery.aggregate_id
              AND a.org_id = delivery.org_id
              AND a.workspace_id = delivery.workspace_id
            FOR SHARE;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'artifact metadata is unavailable in the leased workspace'
                    USING ERRCODE = '42501';
            END IF;

            expected_key := format(
                '%s/%s/%s', artifact.org_id, artifact.workspace_id, artifact.id
            );

            IF artifact.scope_type <> 'workspace'
               OR artifact.scope_id <> artifact.workspace_id
               OR delivery.payload ->> 'artifact_version'
                    IS DISTINCT FROM artifact.version::text THEN
                RAISE EXCEPTION 'artifact operation version or scope is stale'
                    USING ERRCODE = '40001';
            END IF;

            IF operation_name = 'store' THEN
                IF artifact.status <> 'initiated'
                   OR artifact.object_key IS NOT NULL
                   OR artifact.object_version IS NOT NULL THEN
                    RAISE EXCEPTION 'artifact store operation is no longer eligible'
                        USING ERRCODE = '40001';
                END IF;
            ELSIF operation_name = 'scan' THEN
                IF artifact.status <> 'scanning'
                   OR artifact.object_key IS DISTINCT FROM expected_key
                   OR artifact.object_version IS NULL
                   OR artifact.sha256 IS NULL
                   OR artifact.sha256 !~ '^[a-f0-9]{64}$'
                   OR artifact.byte_size <= 0 THEN
                    RAISE EXCEPTION 'artifact scan operation lacks exact stored-object evidence'
                        USING ERRCODE = '23514';
                END IF;
            ELSIF operation_name = 'delete' THEN
                IF artifact.status <> 'deleting'
                   OR artifact.legal_hold IS TRUE
                   OR artifact.object_key IS DISTINCT FROM expected_key
                   OR artifact.object_version IS NULL THEN
                    RAISE EXCEPTION 'artifact delete operation is not eligible or lacks exact object version'
                        USING ERRCODE = '23514';
                END IF;
            END IF;

            RETURN QUERY SELECT
                artifact.org_id::text,
                artifact.workspace_id::text,
                artifact.id::text,
                operation_name,
                artifact.version,
                artifact.storage_provider::text,
                CASE WHEN operation_name = 'store'
                     THEN expected_key ELSE artifact.object_key END::text,
                artifact.object_version::text,
                artifact.sha256::text,
                artifact.byte_size::bigint,
                artifact.media_type::text,
                artifact.classification::text,
                artifact.legal_hold,
                artifact.status::text;
        END
        $function$
    """)

    op.execute("""
        ALTER FUNCTION agency_os_private.read_artifact_operation_context(text, integer)
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.read_artifact_operation_context(text, integer)
        FROM PUBLIC, agency_os_app
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION
            agency_os_private.read_artifact_operation_context(text, integer)
        TO agency_os_worker
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing the lease-bound artifact worker "
        "capability would remove a required authorization boundary."
    )
