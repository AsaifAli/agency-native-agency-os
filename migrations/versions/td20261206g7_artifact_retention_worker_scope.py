"""Purge derived artifact text through a workspace-capability-bound worker RPC."""
from alembic import op

revision = "td20261206g7"
down_revision = "td20261206f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.purge_expired_artifact_extracted_content(
            p_limit integer,
            p_age_days integer
        )
        RETURNS TABLE (artifact_id text, org_id text, workspace_id text)
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            scope_row record;
            scope_count integer;
        BEGIN
            IF session_user <> 'agency_os_worker'
               OR p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 1000
               OR p_age_days IS NULL OR p_age_days NOT BETWEEN 1 AND 3650 THEN
                RAISE EXCEPTION 'invalid artifact retention request'
                    USING ERRCODE = '22023';
            END IF;

            SELECT count(*) INTO scope_count
              FROM agency_os_private.worker_workspace_transaction_context AS ctx
             WHERE ctx.backend_pid = pg_backend_pid()
               AND ctx.transaction_id = txid_current()
               AND agency_os_private.worker_has_workspace_context(ctx.org_id, ctx.workspace_id);

            IF scope_count <> 1 THEN
                RAISE EXCEPTION 'exactly one active workspace maintenance capability is required'
                    USING ERRCODE = '42501';
            END IF;

            SELECT ctx.org_id, ctx.workspace_id
              INTO scope_row
              FROM agency_os_private.worker_workspace_transaction_context AS ctx
             WHERE ctx.backend_pid = pg_backend_pid()
               AND ctx.transaction_id = txid_current()
               AND agency_os_private.worker_has_workspace_context(ctx.org_id, ctx.workspace_id);

            RETURN QUERY
            WITH due AS (
                SELECT a.id
                  FROM public.artifacts AS a
                 WHERE a.org_id = scope_row.org_id
                   AND a.workspace_id = scope_row.workspace_id
                   AND a.content_inspected_at IS NOT NULL
                   AND (
                       a.content_inspected_at <= clock_timestamp() - make_interval(days => p_age_days)
                       OR (a.retention_until IS NOT NULL AND a.retention_until <= clock_timestamp())
                   )
                   AND a.legal_hold IS FALSE
                   AND a.content_inspection_status = 'inspected'
                   AND a.extracted_text IS NOT NULL
                 ORDER BY a.content_inspected_at ASC, a.id ASC
                 LIMIT p_limit
                 FOR UPDATE SKIP LOCKED
            )
            UPDATE public.artifacts AS a
               SET content_inspection_status = 'erased',
                   extracted_text = NULL,
                   extracted_text_sha256 = NULL,
                   content_redaction_counts = '{}'::json,
                   content_parser = NULL,
                   content_parser_version = NULL,
                   updated_at = clock_timestamp()
              FROM due
             WHERE a.id = due.id
               AND a.org_id = scope_row.org_id
               AND a.workspace_id = scope_row.workspace_id
            RETURNING a.id, a.org_id, a.workspace_id;
        END
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.purge_expired_artifact_extracted_content(integer, integer)
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION agency_os_private.purge_expired_artifact_extracted_content(integer, integer)
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION agency_os_private.purge_expired_artifact_extracted_content(integer, integer)
        TO agency_os_worker
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""
            REVOKE ALL ON FUNCTION agency_os_private.purge_expired_artifact_extracted_content(integer, integer)
            FROM PUBLIC, agency_os_app, agency_os_worker
        """)
        op.execute("""
            DROP FUNCTION agency_os_private.purge_expired_artifact_extracted_content(integer, integer)
        """)
