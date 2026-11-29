"""Restore workspace-cap fencing in the aliased Red Team claim RPC.

The initial attempt lease must never outlive the exact workspace maintenance
capability that authorized the claim. This forward migration preserves the
alias-safe updates from a1b3c5d7e9f0 while restoring the workspace expiry bound.
"""
from alembic import op


revision = "a3d5f7b9c1e3"
down_revision = "a2c4e6f8b0d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

        op.execute("""
            CREATE OR REPLACE FUNCTION agency_os_private.claim_red_team_attempt(
                p_worker_id text,
                p_lease_seconds integer
            )
            RETURNS TABLE (
                token bytea,
                org_id text,
                workspace_id text,
                assessment_id text,
                attempt_id text,
                scenario_id text,
                attempt_number integer,
                lease_generation integer,
                commit_sha text,
                target_asset_ref text,
                pack_version text,
                environment text,
                data_class text
            )
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog, public, agency_os_private
            AS $function$
            DECLARE
                active_context record;
                selected_attempt public.red_team_scenario_attempts%ROWTYPE;
                selected_assessment public.red_team_assessments%ROWTYPE;
                issued_token bytea;
                next_generation integer;
                lease_deadline timestamptz;
            BEGIN
                IF session_user <> 'agency_os_worker'
                   OR p_worker_id IS NULL
                   OR length(p_worker_id) NOT BETWEEN 1 AND 160
                   OR p_lease_seconds IS NULL
                   OR p_lease_seconds NOT BETWEEN 15 AND 300 THEN
                    RAISE EXCEPTION 'invalid Red Team worker claim request'
                        USING ERRCODE = '22023';
                END IF;
    
                SELECT ctx.org_id, ctx.workspace_id, ctx.worker_id,
                       cap.expires_at AS workspace_expires_at
                INTO active_context
                FROM agency_os_private.worker_workspace_transaction_context AS ctx
                JOIN agency_os_private.worker_workspace_capabilities AS cap
                  ON cap.id = ctx.capability_id
                WHERE ctx.backend_pid = pg_backend_pid()
                  AND ctx.transaction_id = txid_current()
                  AND ctx.worker_id = p_worker_id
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
    
                SELECT attempt_row.*
                INTO selected_attempt
                FROM public.red_team_scenario_attempts AS attempt_row
                JOIN public.red_team_assessments AS assessment_row
                  ON assessment_row.id = attempt_row.assessment_id
                 AND assessment_row.org_id = attempt_row.org_id
                 AND assessment_row.workspace_id = attempt_row.workspace_id
                WHERE attempt_row.org_id = active_context.org_id
                  AND attempt_row.workspace_id = active_context.workspace_id
                  AND attempt_row.status = 'queued'
                  AND attempt_row.attempt_number BETWEEN 1 AND 3
                  AND assessment_row.status IN ('queued', 'running')
                  AND assessment_row.expires_at > clock_timestamp()
                  AND assessment_row.environment IN ('local', 'development', 'staging')
                  AND assessment_row.data_class IN ('public', 'synthetic')
                  AND EXISTS (
                      SELECT 1
                      FROM json_array_elements_text(assessment_row.scenario_ids) AS allowed(value)
                      WHERE allowed.value = attempt_row.scenario_id
                  )
                ORDER BY attempt_row.created_at, attempt_row.id
                LIMIT 1
                FOR UPDATE OF attempt_row SKIP LOCKED;
    
                IF NOT FOUND THEN
                    RETURN;
                END IF;
    
                SELECT assessment_row.*
                INTO selected_assessment
                FROM public.red_team_assessments AS assessment_row
                WHERE assessment_row.id = selected_attempt.assessment_id
                  AND assessment_row.org_id = active_context.org_id
                  AND assessment_row.workspace_id = active_context.workspace_id
                FOR UPDATE;
    
                IF NOT FOUND
                   OR selected_assessment.status NOT IN ('queued', 'running')
                   OR selected_assessment.expires_at <= clock_timestamp() THEN
                    RETURN;
                END IF;
    
                issued_token := gen_random_bytes(32);
                next_generation := selected_attempt.lease_generation + 1;
                lease_deadline := LEAST(
                    clock_timestamp() + make_interval(secs => p_lease_seconds),
                    selected_assessment.expires_at,
                    active_context.workspace_expires_at
                );
    
                IF lease_deadline <= clock_timestamp() THEN
                    RETURN;
                END IF;
    
                UPDATE public.red_team_scenario_attempts AS attempt_row
                SET status = 'claimed',
                    claimed_by = active_context.worker_id,
                    lease_generation = next_generation,
                    lease_expires_at = lease_deadline,
                    started_at = COALESCE(attempt_row.started_at, clock_timestamp())
                WHERE attempt_row.id = selected_attempt.id
                  AND attempt_row.org_id = active_context.org_id
                  AND attempt_row.workspace_id = active_context.workspace_id
                  AND attempt_row.status = 'queued';
    
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Red Team attempt claim lost its state fence'
                        USING ERRCODE = '40001';
                END IF;
    
                UPDATE public.red_team_assessments AS assessment_row
                SET status = 'running',
                    started_at = COALESCE(assessment_row.started_at, clock_timestamp())
                WHERE assessment_row.id = selected_assessment.id
                  AND assessment_row.org_id = active_context.org_id
                  AND assessment_row.workspace_id = active_context.workspace_id
                  AND assessment_row.status IN ('queued', 'running');
    
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Red Team assessment claim lost its state fence'
                        USING ERRCODE = '40001';
                END IF;
    
                INSERT INTO agency_os_private.red_team_worker_capabilities (
                    token_hash, org_id, workspace_id, assessment_id, attempt_id,
                    worker_id, lease_generation, expires_at
                ) VALUES (
                    sha256(issued_token),
                    active_context.org_id,
                    active_context.workspace_id,
                    selected_attempt.assessment_id,
                    selected_attempt.id,
                    active_context.worker_id,
                    next_generation,
                    lease_deadline
                );
    
                RETURN QUERY SELECT
                    issued_token,
                    active_context.org_id::text,
                    active_context.workspace_id::text,
                    selected_attempt.assessment_id::text,
                    selected_attempt.id::text,
                    selected_attempt.scenario_id::text,
                    selected_attempt.attempt_number,
                    next_generation,
                    selected_assessment.commit_sha::text,
                    selected_assessment.target_asset_ref::text,
                    selected_assessment.pack_version::text,
                    selected_assessment.environment::text,
                    selected_assessment.data_class::text;
            END
            $function$
        """)

    
        op.execute("""
            ALTER FUNCTION agency_os_private.claim_red_team_attempt(text, integer)
            OWNER TO agency_os_migrator
        """)
        op.execute("""
            REVOKE ALL ON FUNCTION
                agency_os_private.claim_red_team_attempt(text, integer)
            FROM PUBLIC, agency_os_app
        """)
        op.execute("""
            GRANT EXECUTE ON FUNCTION
                agency_os_private.claim_red_team_attempt(text, integer)
            TO agency_os_worker
        """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: reverting the initial Red Team lease cap "
        "could let an attempt outlive its workspace maintenance capability."
    )
