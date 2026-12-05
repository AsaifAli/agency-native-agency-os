"""Read Red Team assessment scope through the live worker capabilities only."""
from alembic import op


revision = "n7p9r1t3v5x7"
down_revision = "m5n7p9q1r3t5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.get_red_team_attempt_scope(
            p_token bytea
        )
        RETURNS TABLE (
            org_id text,
            workspace_id text,
            assessment_id text,
            attempt_id text,
            scenario_id text,
            target_asset_ref text,
            commit_sha text,
            environment text,
            data_class text,
            pack_version text,
            authorization_ref text,
            authorized_by_user_id text,
            authorized_at timestamptz,
            expires_at timestamptz
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            active_context record;
            active_capability agency_os_private.red_team_worker_capabilities%ROWTYPE;
            active_attempt public.red_team_scenario_attempts%ROWTYPE;
            active_assessment public.red_team_assessments%ROWTYPE;
        BEGIN
            IF session_user <> 'agency_os_worker'
               OR p_token IS NULL
               OR octet_length(p_token) <> 32 THEN
                RAISE EXCEPTION 'invalid Red Team scope request'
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

            SELECT capability.*
            INTO active_capability
            FROM agency_os_private.red_team_worker_capabilities AS capability
            WHERE capability.token_hash = sha256(p_token)
              AND capability.org_id = active_context.org_id
              AND capability.workspace_id = active_context.workspace_id
              AND capability.worker_id = active_context.worker_id
              AND capability.invalidated_at IS NULL
              AND capability.expires_at > clock_timestamp()
            FOR UPDATE;

            IF NOT FOUND THEN
                RETURN;
            END IF;

            SELECT attempt_row.*
            INTO active_attempt
            FROM public.red_team_scenario_attempts AS attempt_row
            WHERE attempt_row.id = active_capability.attempt_id
              AND attempt_row.org_id = active_context.org_id
              AND attempt_row.workspace_id = active_context.workspace_id
              AND attempt_row.status = 'claimed'
              AND attempt_row.attempt_number BETWEEN 1 AND 3
              AND attempt_row.claimed_by = active_context.worker_id
              AND attempt_row.lease_generation = active_capability.lease_generation
              AND attempt_row.lease_expires_at > clock_timestamp()
            FOR UPDATE;

            IF NOT FOUND THEN
                RETURN;
            END IF;

            SELECT assessment_row.*
            INTO active_assessment
            FROM public.red_team_assessments AS assessment_row
            WHERE assessment_row.id = active_capability.assessment_id
              AND assessment_row.org_id = active_context.org_id
              AND assessment_row.workspace_id = active_context.workspace_id
              AND assessment_row.status = 'running'
              AND assessment_row.environment IN ('local', 'development', 'staging')
              AND assessment_row.data_class IN ('public', 'synthetic')
              AND assessment_row.expires_at > clock_timestamp()
            FOR UPDATE;

            IF NOT FOUND
               OR active_attempt.assessment_id <> active_assessment.id
               OR active_attempt.org_id <> active_assessment.org_id
               OR active_attempt.workspace_id <> active_assessment.workspace_id
               OR NOT (
                   active_assessment.scenario_ids::jsonb
                   @> to_jsonb(ARRAY[active_attempt.scenario_id])
               ) THEN
                RETURN;
            END IF;

            RETURN QUERY SELECT
                active_assessment.org_id::text,
                active_assessment.workspace_id::text,
                active_assessment.id::text,
                active_attempt.id::text,
                active_attempt.scenario_id::text,
                active_assessment.target_asset_ref::text,
                active_assessment.commit_sha::text,
                active_assessment.environment::text,
                active_assessment.data_class::text,
                active_assessment.pack_version::text,
                active_assessment.authorization_ref::text,
                active_assessment.authorized_by_user_id::text,
                active_assessment.created_at,
                active_assessment.expires_at;
        END
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.get_red_team_attempt_scope(bytea)
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION agency_os_private.get_red_team_attempt_scope(bytea)
        FROM PUBLIC, agency_os_app
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION agency_os_private.get_red_team_attempt_scope(bytea)
        TO agency_os_worker
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: Red Team worker scope reads must remain "
        "capability-fenced and must not revert to direct table SELECT access."
    )
