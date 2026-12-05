"""Add capability-checked load and atomic advance RPCs for evidence inventory scans."""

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
            org_id text,
            workspace_id text,
            key_marker text,
            version_marker text,
            offset_value integer,
            status text,
            page_count integer,
            version_count integer,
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
                RAISE EXCEPTION 'worker role required'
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

            RETURN QUERY
            SELECT active_scope.org_id::text, active_scope.workspace_id::text,
                   scan.key_marker::text, scan.version_marker::text,
                   COALESCE(scan.next_offset, 0)::integer,
                   COALESCE(scan.status, 'ready')::text,
                   COALESCE(scan.page_count, 0)::integer,
                   COALESCE(scan.version_count, 0)::integer,
                   scan.completed_at
            FROM (SELECT 1) AS singleton
            LEFT JOIN public.red_team_evidence_inventory_scans AS scan
              ON scan.org_id = active_scope.org_id
             AND scan.workspace_id = active_scope.workspace_id;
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
        DECLARE active_scope record; scan_row record;
        BEGIN
            IF session_user <> 'agency_os_worker'
               OR p_expected_offset IS NULL OR p_expected_offset < 0
               OR p_next_offset IS NULL OR p_next_offset < 0
               OR p_version_count IS NULL OR p_version_count NOT BETWEEN 0 AND 1000
               OR p_is_complete IS NULL
               OR (p_expected_key_marker IS NOT NULL AND (
                    length(p_expected_key_marker) NOT BETWEEN 1 AND 1024
                    OR p_expected_key_marker ~ '[^!-~]'
               ))
               OR (p_expected_version_marker IS NOT NULL AND (
                    p_expected_key_marker IS NULL
                    OR length(p_expected_version_marker) NOT BETWEEN 1 AND 1024
                    OR p_expected_version_marker ~ '[^!-~]'
               ))
               OR (p_next_key_marker IS NOT NULL AND (
                    length(p_next_key_marker) NOT BETWEEN 1 AND 1024
                    OR p_next_key_marker ~ '[^!-~]'
               ))
               OR (p_next_version_marker IS NOT NULL AND (
                    p_next_key_marker IS NULL
                    OR length(p_next_version_marker) NOT BETWEEN 1 AND 1024
                    OR p_next_version_marker ~ '[^!-~]'
               ))
               OR (p_expected_key_marker IS NOT NULL AND p_expected_offset <> 0)
               OR (p_next_key_marker IS NOT NULL AND p_next_offset <> 0)
               OR (p_is_complete AND (
                    p_next_key_marker IS NOT NULL
                    OR p_next_version_marker IS NOT NULL
                    OR p_next_offset <> 0
               ))
               OR (NOT p_is_complete AND p_next_key_marker IS NULL
                    AND p_next_offset = 0) THEN
                RAISE EXCEPTION 'invalid Red Team inventory cursor advance'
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

            SELECT scan.id, scan.key_marker, scan.version_marker, scan.next_offset,
                   scan.status, scan.page_count, scan.version_count
            INTO scan_row
            FROM public.red_team_evidence_inventory_scans AS scan
            WHERE scan.org_id = active_scope.org_id
              AND scan.workspace_id = active_scope.workspace_id
            FOR UPDATE;

            IF NOT FOUND THEN
                IF p_expected_key_marker IS NOT NULL
                   OR p_expected_version_marker IS NOT NULL
                   OR p_expected_offset <> 0 THEN
                    RETURN false;
                END IF;

                INSERT INTO public.red_team_evidence_inventory_scans (
                    id, org_id, workspace_id, key_marker, version_marker, next_offset,
                    status, page_count, version_count, started_at, completed_at,
                    last_error_code, created_at, updated_at
                ) VALUES (
                    gen_random_uuid()::text,
                    active_scope.org_id, active_scope.workspace_id,
                    CASE WHEN p_is_complete THEN NULL ELSE p_next_key_marker END,
                    CASE WHEN p_is_complete THEN NULL ELSE p_next_version_marker END,
                    CASE WHEN p_is_complete THEN 0 ELSE p_next_offset END,
                    CASE WHEN p_is_complete THEN 'complete' ELSE 'scanning' END,
                    1, p_version_count, clock_timestamp(),
                    CASE WHEN p_is_complete THEN clock_timestamp() ELSE NULL END,
                    NULL, clock_timestamp(), clock_timestamp()
                )
                RETURNING id, key_marker, version_marker, next_offset, status,
                          page_count, version_count
                INTO scan_row;
            ELSE
                IF scan_row.status = 'complete'
                   OR scan_row.key_marker IS DISTINCT FROM p_expected_key_marker
                   OR scan_row.version_marker IS DISTINCT FROM p_expected_version_marker
                   OR scan_row.next_offset <> p_expected_offset THEN
                    RETURN false;
                END IF;

                UPDATE public.red_team_evidence_inventory_scans AS scan
                SET key_marker = CASE WHEN p_is_complete THEN NULL ELSE p_next_key_marker END,
                    version_marker = CASE WHEN p_is_complete THEN NULL ELSE p_next_version_marker END,
                    next_offset = CASE WHEN p_is_complete THEN 0 ELSE p_next_offset END,
                    status = CASE WHEN p_is_complete THEN 'complete' ELSE 'scanning' END,
                    page_count = scan.page_count + 1,
                    version_count = scan.version_count + p_version_count,
                    started_at = COALESCE(scan.started_at, clock_timestamp()),
                    completed_at = CASE WHEN p_is_complete THEN clock_timestamp() ELSE NULL END,
                    last_error_code = NULL,
                    updated_at = clock_timestamp()
                WHERE scan.id = scan_row.id
                RETURNING scan.id, scan.key_marker, scan.version_marker, scan.next_offset,
                          scan.status, scan.page_count, scan.version_count
                INTO scan_row;
            END IF;

            INSERT INTO public.audit_events (
                id, org_id, workspace_id, actor_user_id, event_type,
                resource_type, resource_id, payload, created_at
            ) VALUES (
                gen_random_uuid()::text,
                active_scope.org_id, active_scope.workspace_id, NULL,
                'red_team.evidence.inventory_page_committed',
                'red_team_evidence_inventory_scan', scan_row.id,
                jsonb_build_object(
                    'page_count', scan_row.page_count,
                    'version_count', scan_row.version_count,
                    'status', scan_row.status
                )::json,
                clock_timestamp()
            );

            RETURN true;
        END
        $function$
    """)

    op.execute("""
        ALTER FUNCTION agency_os_private.load_red_team_evidence_inventory_scan()
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.advance_red_team_evidence_inventory_scan(
            text, text, integer, text, text, integer, integer, boolean
        ) OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.load_red_team_evidence_inventory_scan()
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.advance_red_team_evidence_inventory_scan(
                text, text, integer, text, text, integer, integer, boolean
            )
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION
            agency_os_private.load_red_team_evidence_inventory_scan()
        TO agency_os_worker
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION
            agency_os_private.advance_red_team_evidence_inventory_scan(
                text, text, integer, text, text, integer, integer, boolean
            )
        TO agency_os_worker
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: inventory scan cursors are durable evidence "
        "reconciliation state; use a reviewed forward migration."
    )
