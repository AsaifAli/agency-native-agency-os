"""Forward-fix inventory cursor RPC result types for databases already at prior head."""

from alembic import op


revision = "t1u3w5y7a9c1"
down_revision = "s9t1v3x5z7b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # Replacing the function preserves its existing owner and execute grants.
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


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: the corrected inventory cursor RPC return "
        "contract is required by the workspace orphan scanner."
    )
