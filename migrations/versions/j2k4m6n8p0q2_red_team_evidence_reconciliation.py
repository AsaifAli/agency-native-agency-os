"""Add workspace-capability-scoped Red Team evidence reconciliation RPCs."""
from alembic import op

revision = "j2k4m6n8p0q2"
down_revision = "i0j2l4n6p8q0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        ALTER TABLE public.red_team_evidence_objects
        ADD COLUMN reconcile_lease_owner varchar(160),
        ADD COLUMN reconcile_lease_expires_at timestamptz,
        ADD COLUMN reconcile_attempts integer NOT NULL DEFAULT 0
    """)
    op.execute("""
        ALTER TABLE public.red_team_evidence_objects
        DROP CONSTRAINT ck_red_team_evidence_status
    """)
    op.execute("""
        ALTER TABLE public.red_team_evidence_objects
        ADD CONSTRAINT ck_red_team_evidence_status
        CHECK (status IN ('verified','unverified','missing','delete_pending','deleted','orphaned','reconciling'))
    """)
    op.execute("""
        ALTER TABLE public.red_team_evidence_objects
        ADD CONSTRAINT ck_red_team_evidence_reconcile_attempts
        CHECK (reconcile_attempts >= 0)
    """)
    op.execute("""
        CREATE INDEX ix_red_team_evidence_reconcile_lease
        ON public.red_team_evidence_objects
            (org_id, workspace_id, status, reconcile_lease_expires_at)
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.list_red_team_evidence_reconciliation(
            p_limit integer
        )
        RETURNS TABLE (
            id text, org_id text, workspace_id text, assessment_id text,
            attempt_id text, scenario_id text, data_class text, scope_sha256 text,
            artifact_id text, object_version_token text, sha256 text,
            byte_size integer, reference text
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        SET row_security = off
        AS $function$
        DECLARE active_scope record;
        BEGIN
            IF session_user <> 'agency_os_worker'
               OR p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 25 THEN
                RAISE EXCEPTION 'invalid Red Team evidence reconciliation request'
                    USING ERRCODE = '22023';
            END IF;

            SELECT ctx.org_id, ctx.workspace_id, ctx.worker_id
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
            WITH candidates AS (
                SELECT evidence.id
                FROM public.red_team_evidence_objects AS evidence
                WHERE evidence.org_id = active_scope.org_id
                  AND evidence.workspace_id = active_scope.workspace_id
                  AND (
                      evidence.status IN ('verified','missing','unverified')
                      OR (
                          evidence.status = 'reconciling'
                          AND (
                              evidence.reconcile_lease_expires_at IS NULL
                              OR evidence.reconcile_lease_expires_at <= clock_timestamp()
                          )
                      )
                  )
                ORDER BY evidence.last_reconciled_at NULLS FIRST,
                         evidence.created_at, evidence.id
                LIMIT p_limit
                FOR UPDATE SKIP LOCKED
            ),
            claimed AS (
                UPDATE public.red_team_evidence_objects AS evidence
                SET status = 'reconciling',
                    reconcile_lease_owner = active_scope.worker_id,
                    reconcile_lease_expires_at = clock_timestamp() + interval '5 minutes',
                    reconcile_attempts = evidence.reconcile_attempts + 1,
                    updated_at = clock_timestamp()
                FROM candidates
                WHERE evidence.id = candidates.id
                RETURNING evidence.*
            )
            SELECT evidence.id::text, evidence.org_id::text,
                   evidence.workspace_id::text, evidence.assessment_id::text,
                   evidence.attempt_id::text, evidence.scenario_id::text,
                   evidence.data_class::text, evidence.scope_sha256::text,
                   evidence.artifact_id::text, evidence.object_version_token::text,
                   evidence.sha256::text, evidence.byte_size, evidence.reference::text
            FROM claimed AS evidence;
        END
        $function$
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.record_red_team_evidence_reconciliation(
            p_evidence_id text,
            p_reference text,
            p_status text,
            p_error_code text
        ) RETURNS boolean
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        SET row_security = off
        AS $function$
        DECLARE active_scope record; changed_row record;
        BEGIN
            IF session_user <> 'agency_os_worker'
               OR p_evidence_id IS NULL OR length(p_evidence_id) <> 36
               OR p_reference IS NULL OR length(p_reference) NOT BETWEEN 1 AND 512
               OR p_status IS NULL OR p_status NOT IN ('verified','missing','unverified')
               OR (p_status = 'verified' AND p_error_code IS NOT NULL)
               OR (p_status = 'missing' AND p_error_code IS DISTINCT FROM 'EVIDENCE_NOT_FOUND')
               OR (p_status = 'unverified' AND (
                    p_error_code IS NULL OR p_error_code NOT IN (
                        'EVIDENCE_METADATA_INVALID',
                        'EVIDENCE_INTEGRITY_MISMATCH',
                        'EVIDENCE_PROVIDER_UNAVAILABLE'
                    )
               )) THEN
                RAISE EXCEPTION 'invalid Red Team evidence reconciliation result'
                    USING ERRCODE = '22023';
            END IF;

            SELECT ctx.org_id, ctx.workspace_id, ctx.worker_id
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

            UPDATE public.red_team_evidence_objects AS evidence
            SET status = p_status,
                last_error_code = p_error_code,
                last_reconciled_at = clock_timestamp(),
                last_verified_at = CASE
                    WHEN p_status = 'verified' THEN clock_timestamp()
                    ELSE evidence.last_verified_at
                END,
                reconcile_lease_owner = NULL,
                reconcile_lease_expires_at = NULL,
                updated_at = clock_timestamp()
            WHERE evidence.id = p_evidence_id
              AND evidence.org_id = active_scope.org_id
              AND evidence.workspace_id = active_scope.workspace_id
              AND evidence.reference = p_reference
              AND evidence.status = 'reconciling'
              AND evidence.reconcile_lease_owner = active_scope.worker_id
              AND evidence.reconcile_lease_expires_at > clock_timestamp()
            RETURNING evidence.id, evidence.org_id, evidence.workspace_id,
                      evidence.assessment_id, evidence.attempt_id
            INTO changed_row;

            IF NOT FOUND THEN
                RETURN false;
            END IF;

            INSERT INTO public.audit_events (
                id, org_id, workspace_id, actor_user_id, event_type,
                resource_type, resource_id, payload, created_at
            ) VALUES (
                gen_random_uuid()::text,
                changed_row.org_id,
                changed_row.workspace_id,
                NULL,
                'red_team.evidence.reconciled',
                'red_team_evidence_object',
                changed_row.id,
                jsonb_build_object(
                    'assessment_id', changed_row.assessment_id,
                    'attempt_id', changed_row.attempt_id,
                    'status', p_status,
                    'error_code', p_error_code
                )::json,
                clock_timestamp()
            );

            RETURN true;
        END
        $function$
    """)

    op.execute("""
        ALTER FUNCTION agency_os_private.list_red_team_evidence_reconciliation(integer)
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.record_red_team_evidence_reconciliation(text, text, text, text)
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.list_red_team_evidence_reconciliation(integer)
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.record_red_team_evidence_reconciliation(text, text, text, text)
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION
            agency_os_private.list_red_team_evidence_reconciliation(integer)
        TO agency_os_worker
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION
            agency_os_private.record_red_team_evidence_reconciliation(text, text, text, text)
        TO agency_os_worker
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: evidence reconciliation RPCs are part of the "
        "release-integrity boundary."
    )
