"""Add capability-scoped atomic provider inventory scan cursor RPCs."""
from alembic import op


revision = "s9t1v3x5z7b9"
down_revision = "q8s0u2w4y6a8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.load_red_team_evidence_inventory_scan()
        RETURNS TABLE (
            org_id text, workspace_id text,
            key_marker text, version_marker text, offset_value integer,
            status text, page_count integer, version_count integer,
            completed_at timestamptz
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        SET row_security = off
        AS $function$
        DECLARE active_scope record;
        BEGIN
            IF session_user <> 'agency_os_worker' THEN
                RAISE EXCEPTION 'invalid Red Team inventory scan request'
                    USING ERRCODE = '42501';
            END IF;

            SELECT ctx.org_id, ctx.workspace_id
            INTO active_scope
            FROM agency_os_private.worker_workspace_transaction_context AS ctx
            JOIN agency_os_private.worker_workspace_capabilities AS cap
              ON cap.id = ctx.capability_id
            WHERE ctx.backend_pid = pg_backend_pid()
              AND ctx.transaction_id = txid_current()
              AND cap.worker_id = ctx.worker_id
              AND cap.org_id = ctx.org_id
              AND cap.workspace_id = ctx.workspace_id
              AND cap.invalidated_at IS NULL
              AND cap.expires_at > clock_timestamp()
              AND agency_os_private.worker_has_workspace_context(
                  ctx.org_id, ctx.workspace_id
              )
            FOR UPDATE OF cap;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'active workspace maintenance capability required'
                    USING ERRCODE = '42501';
            END IF;

            INSERT INTO public.red_team_evidence_inventory_scans (
                id, org_id, workspace_id, status, next_offset,
                page_count, version_count, created_at, updated_at
            ) VALUES (
                gen_random_uuid()::text, active_scope.org_id,
                active_scope.workspace_id, 'ready', 0, 0, 0,
                clock_timestamp(), clock_timestamp()
            )
            ON CONFLICT (org_id, workspace_id) DO NOTHING;

            UPDATE public.red_team_evidence_inventory_scans AS scan
            SET key_marker = NULL, version_marker = NULL, next_offset = 0,
                status = 'ready', page_count = 0, version_count = 0,
                started_at = NULL, completed_at = NULL, last_error_code = NULL,
                updated_at = clock_timestamp()
            WHERE scan.org_id = active_scope.org_id
              AND scan.workspace_id = active_scope.workspace_id
              AND scan.status = 'complete'
              AND scan.completed_at < clock_timestamp() - interval '24 hours';

            RETURN QUERY
            SELECT scan.org_id, scan.workspace_id,
                   scan.key_marker, scan.version_marker, scan.next_offset,
                   scan.status, scan.page_count, scan.version_count,
                   scan.completed_at
            FROM public.red_team_evidence_inventory_scans AS scan
            WHERE scan.org_id = active_scope.org_id
              AND scan.workspace_id = active_scope.workspace_id
            FOR UPDATE;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.advance_red_team_evidence_inventory_scan(
            p_expected_key_marker text,
            p_expected_version_marker text,
            p_expected_offset integer,
            p_next_key_marker text,
            p_next_version_marker text,
            p_next_offset integer,
            p_version_count integer,
            p_is_complete boolean
        ) RETURNS boolean
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        SET row_security = off
        AS $function$
        DECLARE active_scope record; changed_rows integer;
        BEGIN
            IF session_user <> 'agency_os_worker'
               OR p_expected_offset IS NULL OR p_expected_offset < 0
               OR p_next_offset IS NULL OR p_next_offset < 0
               OR p_version_count IS NULL OR p_version_count NOT BETWEEN 0 AND 1000
               OR p_is_complete IS NULL
               OR (p_next_key_marker IS NOT NULL AND (
                    length(p_next_key_marker) NOT BETWEEN 1 AND 1024
                    OR p_next_key_marker ~ '[^!-~]'
               ))
               OR (p_next_version_marker IS NOT NULL AND (
                    p_next_key_marker IS NULL
                    OR length(p_next_version_marker) NOT BETWEEN 1 AND 1024
                    OR p_next_version_marker ~ '[^!-~]'
               ))
               OR (p_expected_key_marker IS NOT NULL AND (
                    length(p_expected_key_marker) NOT BETWEEN 1 AND 1024
                    OR p_expected_key_marker ~ '[^!-~]'
               ))
               OR (p_expected_version_marker IS NOT NULL AND (
                    p_expected_key_marker IS NULL
                    OR length(p_expected_version_marker) NOT BETWEEN 1 AND 1024
                    OR p_expected_version_marker ~ '[^!-~]'
               ))
               OR (p_next_key_marker IS NOT NULL AND p_next_offset <> 0)
               OR (p_expected_key_marker IS NOT NULL AND p_expected_offset <> 0)
               OR (NOT p_is_complete AND p_next_key_marker IS NULL AND p_next_offset = 0) THEN
                RAISE EXCEPTION 'invalid Red Team inventory cursor update'
                    USING ERRCODE = '22023';
            END IF;

            SELECT ctx.org_id, ctx.workspace_id
            INTO active_scope
            FROM agency_os_private.worker_workspace_transaction_context AS ctx
            JOIN agency_os_private.worker_workspace_capabilities AS cap
              ON cap.id = ctx.capability_id
            WHERE ctx.backend_pid = pg_backend_pid()
              AND ctx.transaction_id = txid_current()
              AND cap.worker_id = ctx.worker_id
              AND cap.org_id = ctx.org_id
              AND cap.workspace_id = ctx.workspace_id
              AND cap.invalidated_at IS NULL
              AND cap.expires_at > clock_timestamp()
              AND agency_os_private.worker_has_workspace_context(
                  ctx.org_id, ctx.workspace_id
              )
            FOR UPDATE OF cap;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'active workspace maintenance capability required'
                    USING ERRCODE = '42501';
            END IF;

            UPDATE public.red_team_evidence_inventory_scans AS scan
            SET key_marker = p_next_key_marker,
                version_marker = p_next_version_marker,
                next_offset = p_next_offset,
                status = CASE WHEN p_is_complete THEN 'complete' ELSE 'scanning' END,
                page_count = scan.page_count + 1,
                version_count = scan.version_count + p_version_count,
                completed_at = CASE WHEN p_is_complete THEN clock_timestamp() ELSE NULL END,
                last_error_code = NULL,
                updated_at = clock_timestamp()
            WHERE scan.org_id = active_scope.org_id
              AND scan.workspace_id = active_scope.workspace_id
              AND scan.status IN ('ready','scanning')
              AND scan.key_marker IS NOT DISTINCT FROM p_expected_key_marker
              AND scan.version_marker IS NOT DISTINCT FROM p_expected_version_marker
              AND scan.next_offset = p_expected_offset;

            GET DIAGNOSTICS changed_rows = ROW_COUNT;
            RETURN changed_rows = 1;
        END
        $function$
    """)

    op.execute("""
        ALTER FUNCTION agency_os_private.load_red_team_evidence_inventory_scan()
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.advance_red_team_evidence_inventory_scan(text, text, integer, text, text, integer, integer, boolean)
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION agency_os_private.load_red_team_evidence_inventory_scan()
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION agency_os_private.advance_red_team_evidence_inventory_scan(text, text, integer, text, text, integer, integer, boolean)
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION agency_os_private.load_red_team_evidence_inventory_scan()
        TO agency_os_worker
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION agency_os_private.advance_red_team_evidence_inventory_scan(text, text, integer, text, text, integer, integer, boolean)
        TO agency_os_worker
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: provider inventory cursor state is required "
        "for idempotent orphan discovery."
    )
