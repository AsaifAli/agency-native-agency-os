"""Add lease renewal for a Red Team attempt under its live workspace capability."""
from alembic import op


revision = "v3c5e7a9b1d2"
down_revision = "u2d4f6a8c0e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.renew_red_team_attempt_lease(
            p_token bytea,
            p_lease_seconds integer
        )
        RETURNS TABLE (lease_expires_at timestamptz)
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            active_context record;
            active_capability agency_os_private.red_team_worker_capabilities%ROWTYPE;
            active_attempt public.red_team_scenario_attempts%ROWTYPE;
            active_assessment public.red_team_assessments%ROWTYPE;
            next_deadline timestamptz;
        BEGIN
            IF session_user <> 'agency_os_worker'
               OR p_token IS NULL
               OR octet_length(p_token) <> 32
               OR p_lease_seconds IS NULL
               OR p_lease_seconds NOT BETWEEN 15 AND 300 THEN
                RAISE EXCEPTION 'invalid Red Team lease renewal request'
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
              AND assessment_row.expires_at > clock_timestamp()
            FOR UPDATE;

            IF NOT FOUND THEN
                RETURN;
            END IF;

            next_deadline := LEAST(
                clock_timestamp() + make_interval(secs => p_lease_seconds),
                active_assessment.expires_at,
                active_context.workspace_expires_at
            );

            IF next_deadline <= clock_timestamp() THEN
                RETURN;
            END IF;

            UPDATE public.red_team_scenario_attempts
            SET lease_expires_at = next_deadline
            WHERE id = active_attempt.id
              AND org_id = active_context.org_id
              AND workspace_id = active_context.workspace_id
              AND status = 'claimed'
              AND claimed_by = active_context.worker_id
              AND lease_generation = active_capability.lease_generation
              AND lease_expires_at > clock_timestamp();

            IF NOT FOUND THEN
                RETURN;
            END IF;

            UPDATE agency_os_private.red_team_worker_capabilities
            SET expires_at = next_deadline
            WHERE id = active_capability.id
              AND invalidated_at IS NULL
              AND expires_at > clock_timestamp();

            IF NOT FOUND THEN
                RAISE EXCEPTION 'Red Team lease capability renewal lost its fence'
                    USING ERRCODE = '40001';
            END IF;

            RETURN QUERY SELECT next_deadline;
        END
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.renew_red_team_attempt_lease(bytea, integer)
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.renew_red_team_attempt_lease(bytea, integer)
        FROM PUBLIC, agency_os_app
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION
            agency_os_private.renew_red_team_attempt_lease(bytea, integer)
        TO agency_os_worker
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing Red Team lease renewal fencing "
        "would weaken active workspace and generation checks."
    )
