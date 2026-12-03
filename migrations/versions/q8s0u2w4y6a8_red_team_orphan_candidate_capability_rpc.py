"""Enforce workspace integrity and capability-gated Red Team orphan recording."""

from alembic import op


revision = "q8s0u2w4y6a8"
down_revision = "p6q8r0t2v4x6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_foreign_key(
        "fk_red_team_evidence_orphan_workspace_scope",
        "red_team_evidence_orphan_candidates",
        "workspaces",
        ["org_id", "workspace_id"],
        ["org_id", "id"],
        ondelete="RESTRICT",
    )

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
        DECLARE
            active_scope record;
            candidate_id text;
            inserted_new boolean;
        BEGIN
            IF session_user <> 'agency_os_worker'
               OR p_artifact_id IS NULL
               OR p_artifact_id !~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
               OR p_object_version_token IS NULL
               OR length(p_object_version_token) NOT BETWEEN 1 AND 256
               OR p_object_version_token !~ '^[!-~]+$'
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

            -- A provider version already represented by the exact evidence
            -- index is not an orphan. Resolve a stale candidate if one exists.
            IF EXISTS (
                SELECT 1
                FROM public.red_team_evidence_objects AS evidence
                WHERE evidence.org_id = active_scope.org_id
                  AND evidence.workspace_id = active_scope.workspace_id
                  AND evidence.artifact_id = lower(p_artifact_id)
                  AND evidence.object_version_token = p_object_version_token
            ) THEN
                UPDATE public.red_team_evidence_orphan_candidates AS candidate
                SET status = 'resolved',
                    resolved_at = COALESCE(candidate.resolved_at, clock_timestamp()),
                    resolution_note = 'Exact version is present in the evidence index',
                    last_seen_at = clock_timestamp(),
                    observation_count = LEAST(candidate.observation_count + 1, 1000000),
                    updated_at = clock_timestamp()
                WHERE candidate.org_id = active_scope.org_id
                  AND candidate.workspace_id = active_scope.workspace_id
                  AND candidate.artifact_id = lower(p_artifact_id)
                  AND candidate.object_version_token = p_object_version_token;
                RETURN true;
            END IF;

            INSERT INTO public.red_team_evidence_orphan_candidates (
                id, org_id, workspace_id, artifact_id, object_version_token,
                is_delete_marker, status, first_seen_at, last_seen_at,
                observation_count, created_at, updated_at
            ) VALUES (
                gen_random_uuid()::text, active_scope.org_id, active_scope.workspace_id,
                lower(p_artifact_id), p_object_version_token, p_is_delete_marker,
                'discovered', clock_timestamp(), clock_timestamp(), 1,
                clock_timestamp(), clock_timestamp()
            )
            ON CONFLICT (org_id, workspace_id, artifact_id, object_version_token)
            DO UPDATE SET
                is_delete_marker = EXCLUDED.is_delete_marker,
                status = CASE
                    WHEN red_team_evidence_orphan_candidates.status = 'resolved'
                    THEN 'discovered'
                    ELSE red_team_evidence_orphan_candidates.status
                END,
                resolved_at = CASE
                    WHEN red_team_evidence_orphan_candidates.status = 'resolved'
                    THEN NULL
                    ELSE red_team_evidence_orphan_candidates.resolved_at
                END,
                resolution_note = CASE
                    WHEN red_team_evidence_orphan_candidates.status = 'resolved'
                    THEN NULL
                    ELSE red_team_evidence_orphan_candidates.resolution_note
                END,
                last_seen_at = clock_timestamp(),
                observation_count = LEAST(
                    red_team_evidence_orphan_candidates.observation_count + 1,
                    1000000
                ),
                updated_at = clock_timestamp()
            RETURNING id INTO candidate_id;

            INSERT INTO public.audit_events (
                id, org_id, workspace_id, actor_user_id, event_type,
                resource_type, resource_id, payload, created_at
            )
            SELECT gen_random_uuid()::text, active_scope.org_id,
                   active_scope.workspace_id, NULL,
                   'red_team.evidence.orphan_candidate_observed',
                   'red_team_evidence_orphan_candidate', candidate_id,
                   jsonb_build_object(
                       'artifact_id', lower(p_artifact_id),
                       'object_version_token_sha256',
                           encode(digest(p_object_version_token, 'sha256'), 'hex'),
                       'is_delete_marker', p_is_delete_marker
                   )::json,
                   clock_timestamp()
            WHERE NOT EXISTS (
                SELECT 1
                FROM public.audit_events AS prior
                WHERE prior.org_id = active_scope.org_id
                  AND prior.workspace_id = active_scope.workspace_id
                  AND prior.event_type = 'red_team.evidence.orphan_candidate_observed'
                  AND prior.resource_type = 'red_team_evidence_orphan_candidate'
                  AND prior.resource_id = candidate_id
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
        "Unsafe downgrade refused: orphan candidate discovery and workspace "
        "integrity are part of the evidence-retention boundary."
    )
