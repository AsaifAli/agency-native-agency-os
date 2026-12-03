"""Add workspace-capability RPC for non-destructive orphan candidate discovery."""
from alembic import op


revision = "q7r9s1u3w5y7"
down_revision = "p6q8r0t2v4x6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.record_red_team_evidence_orphan_candidate(
            p_artifact_id text,
            p_object_version_token text,
            p_is_delete_marker boolean
        ) RETURNS boolean
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        SET row_security = off
        AS $function$
        DECLARE active_scope record; candidate record; encoded_version_token text;
        BEGIN
            IF session_user <> 'agency_os_worker'
               OR p_artifact_id IS NULL
               OR p_artifact_id !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
               OR p_object_version_token IS NULL
               OR length(p_object_version_token) NOT BETWEEN 1 AND 256
               OR p_object_version_token ~ '[^!-~]'
               OR p_is_delete_marker IS NULL THEN
                RAISE EXCEPTION 'invalid Red Team orphan candidate request'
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

            -- The evidence index stores canonical base64url version tokens,
            -- while provider inventory returns the raw immutable provider ID.
            encoded_version_token := rtrim(translate(
                replace(encode(convert_to(p_object_version_token, 'UTF8'), 'base64'), chr(10), ''),
                '+/', '-_'
            ), '=');

            -- Exact indexed versions are not orphans. The artifact ID alone
            -- is intentionally insufficient: every provider version is compared.
            IF EXISTS (
                SELECT 1
                FROM public.red_team_evidence_objects AS evidence
                WHERE evidence.org_id = active_scope.org_id
                  AND evidence.workspace_id = active_scope.workspace_id
                  AND evidence.artifact_id = p_artifact_id
                  AND evidence.object_version_token = encoded_version_token
            ) THEN
                RETURN true;
            END IF;

            INSERT INTO public.red_team_evidence_orphan_candidates (
                id, org_id, workspace_id, artifact_id, object_version_token,
                is_delete_marker, status, first_seen_at, last_seen_at,
                observation_count, created_at, updated_at
            ) VALUES (
                gen_random_uuid()::text,
                active_scope.org_id, active_scope.workspace_id,
                p_artifact_id, p_object_version_token,
                p_is_delete_marker, 'discovered',
                clock_timestamp(), clock_timestamp(), 1,
                clock_timestamp(), clock_timestamp()
            )
            ON CONFLICT (
                org_id, workspace_id, artifact_id, object_version_token
            ) DO UPDATE SET
                last_seen_at = clock_timestamp(),
                observation_count = LEAST(
                    public.red_team_evidence_orphan_candidates.observation_count + 1,
                    1000000
                ),
                status = CASE
                    WHEN public.red_team_evidence_orphan_candidates.status = 'resolved'
                    THEN 'manual_review'
                    ELSE public.red_team_evidence_orphan_candidates.status
                END,
                is_delete_marker = EXCLUDED.is_delete_marker,
                updated_at = clock_timestamp()
            RETURNING id, org_id, workspace_id, artifact_id,
                      object_version_token, observation_count
            INTO candidate;

            INSERT INTO public.audit_events (
                id, org_id, workspace_id, actor_user_id, event_type,
                resource_type, resource_id, payload, created_at
            ) VALUES (
                gen_random_uuid()::text,
                candidate.org_id, candidate.workspace_id, NULL,
                'red_team.evidence.orphan_candidate.observed',
                'red_team_evidence_orphan_candidate',
                candidate.id,
                jsonb_build_object(
                    'artifact_id', candidate.artifact_id,
                    'observation_count', candidate.observation_count
                )::json,
                clock_timestamp()
            );

            RETURN true;
        END
        $function$
    """)

    op.execute("""
        ALTER FUNCTION agency_os_private.record_red_team_evidence_orphan_candidate(text, text, boolean)
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.record_red_team_evidence_orphan_candidate(text, text, boolean)
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION
            agency_os_private.record_red_team_evidence_orphan_candidate(text, text, boolean)
        TO agency_os_worker
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: orphan candidate observations are audit evidence; "
        "use a reviewed forward migration."
    )
