"""Recover expired Red Team attempts within the active workspace capability."""
from alembic import op


revision = "w5d7f9a1c3e4"
down_revision = "v4c6e8a0b2d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE TABLE agency_os_private.red_team_worker_recovery_events (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id varchar(36) NOT NULL,
            workspace_id varchar(36) NOT NULL,
            assessment_id varchar(36) NOT NULL,
            attempt_id varchar(36) NOT NULL,
            next_attempt_id varchar(36),
            worker_id varchar(160) NOT NULL,
            lease_generation integer NOT NULL CHECK (lease_generation > 0),
            action varchar(24) NOT NULL
                CHECK (action IN ('requeued', 'attempts_exhausted', 'assessment_expired')),
            recovered_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            FOREIGN KEY (org_id, workspace_id, assessment_id)
                REFERENCES public.red_team_assessments
                    (org_id, workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (org_id, workspace_id, attempt_id)
                REFERENCES public.red_team_scenario_attempts
                    (org_id, workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (org_id, workspace_id, next_attempt_id)
                REFERENCES public.red_team_scenario_attempts
                    (org_id, workspace_id, id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        ALTER TABLE agency_os_private.red_team_worker_recovery_events
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON TABLE agency_os_private.red_team_worker_recovery_events
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        CREATE INDEX red_team_worker_recovery_scope_idx
        ON agency_os_private.red_team_worker_recovery_events
            (org_id, workspace_id, recovered_at)
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.recover_expired_red_team_attempts(
            p_batch_size integer
        )
        RETURNS integer
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            active_context record;
            expired_row record;
            retry_attempt_id varchar(36);
            recovery_action varchar(24);
            recovered_count integer := 0;
        BEGIN
            IF session_user <> 'agency_os_worker'
               OR p_batch_size IS NULL
               OR p_batch_size NOT BETWEEN 1 AND 100 THEN
                RAISE EXCEPTION 'invalid Red Team recovery request'
                    USING ERRCODE = '22023';
            END IF;

            SELECT ctx.org_id, ctx.workspace_id, ctx.worker_id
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

            FOR expired_row IN
                SELECT
                    attempt_row.id AS attempt_id,
                    attempt_row.assessment_id,
                    attempt_row.scenario_id,
                    attempt_row.attempt_number,
                    attempt_row.lease_generation,
                    attempt_row.claimed_by,
                    assessment_row.status AS assessment_status,
                    assessment_row.expires_at AS assessment_expires_at,
                    capability.id AS capability_id
                FROM public.red_team_scenario_attempts AS attempt_row
                JOIN public.red_team_assessments AS assessment_row
                  ON assessment_row.id = attempt_row.assessment_id
                 AND assessment_row.org_id = attempt_row.org_id
                 AND assessment_row.workspace_id = attempt_row.workspace_id
                JOIN agency_os_private.red_team_worker_capabilities AS capability
                  ON capability.attempt_id = attempt_row.id
                 AND capability.org_id = attempt_row.org_id
                 AND capability.workspace_id = attempt_row.workspace_id
                 AND capability.lease_generation = attempt_row.lease_generation
                WHERE attempt_row.org_id = active_context.org_id
                  AND attempt_row.workspace_id = active_context.workspace_id
                  AND attempt_row.status = 'claimed'
                  AND attempt_row.lease_expires_at <= clock_timestamp()
                  AND capability.invalidated_at IS NULL
                ORDER BY attempt_row.lease_expires_at, attempt_row.id
                LIMIT p_batch_size
                FOR UPDATE OF attempt_row, assessment_row, capability SKIP LOCKED
            LOOP
                retry_attempt_id := NULL;
                recovery_action := 'attempts_exhausted';

                UPDATE agency_os_private.red_team_worker_capabilities
                SET invalidated_at = clock_timestamp()
                WHERE id = expired_row.capability_id
                  AND invalidated_at IS NULL;

                UPDATE public.red_team_scenario_attempts
                SET status = 'abandoned',
                    finished_at = clock_timestamp(),
                    error_code = 'WORKER_LEASE_EXPIRED'
                WHERE id = expired_row.attempt_id
                  AND org_id = active_context.org_id
                  AND workspace_id = active_context.workspace_id
                  AND status = 'claimed'
                  AND lease_generation = expired_row.lease_generation
                  AND lease_expires_at <= clock_timestamp();

                IF NOT FOUND THEN
                    CONTINUE;
                END IF;

                IF expired_row.attempt_number < 3
                   AND expired_row.assessment_status IN ('queued', 'running')
                   AND expired_row.assessment_expires_at > clock_timestamp() THEN
                    INSERT INTO public.red_team_scenario_attempts (
                        id, org_id, workspace_id, assessment_id, scenario_id,
                        attempt_number, status, result, evidence_references,
                        error_code, started_at, finished_at, created_at
                    ) VALUES (
                        gen_random_uuid()::text,
                        active_context.org_id,
                        active_context.workspace_id,
                        expired_row.assessment_id,
                        expired_row.scenario_id,
                        expired_row.attempt_number + 1,
                        'queued',
                        '{}'::json,
                        '[]'::json,
                        NULL,
                        NULL,
                        NULL,
                        clock_timestamp()
                    )
                    ON CONFLICT (
                        org_id, workspace_id, assessment_id,
                        scenario_id, attempt_number
                    ) DO NOTHING
                    RETURNING id INTO retry_attempt_id;

                    IF retry_attempt_id IS NULL THEN
                        SELECT id INTO retry_attempt_id
                        FROM public.red_team_scenario_attempts
                        WHERE org_id = active_context.org_id
                          AND workspace_id = active_context.workspace_id
                          AND assessment_id = expired_row.assessment_id
                          AND scenario_id = expired_row.scenario_id
                          AND attempt_number = expired_row.attempt_number + 1
                          AND status = 'queued';
                    END IF;

                    IF retry_attempt_id IS NOT NULL THEN
                        recovery_action := 'requeued';
                    END IF;
                ELSIF expired_row.assessment_expires_at <= clock_timestamp()
                   OR expired_row.assessment_status NOT IN ('queued', 'running') THEN
                    recovery_action := 'assessment_expired';
                END IF;

                IF recovery_action <> 'requeued' THEN
                    UPDATE public.red_team_assessments AS assessment_row
                    SET status = 'incomplete',
                        finished_at = COALESCE(finished_at, clock_timestamp())
                    WHERE assessment_row.id = expired_row.assessment_id
                      AND assessment_row.org_id = active_context.org_id
                      AND assessment_row.workspace_id = active_context.workspace_id
                      AND assessment_row.status IN ('queued', 'running')
                      AND NOT EXISTS (
                          SELECT 1
                          FROM public.red_team_scenario_attempts AS pending_attempt
                          WHERE pending_attempt.org_id = active_context.org_id
                            AND pending_attempt.workspace_id = active_context.workspace_id
                            AND pending_attempt.assessment_id = expired_row.assessment_id
                            AND pending_attempt.status IN ('queued', 'claimed', 'running')
                      );
                END IF;

                INSERT INTO agency_os_private.red_team_worker_recovery_events (
                    org_id, workspace_id, assessment_id, attempt_id,
                    next_attempt_id, worker_id, lease_generation, action
                ) VALUES (
                    active_context.org_id,
                    active_context.workspace_id,
                    expired_row.assessment_id,
                    expired_row.attempt_id,
                    retry_attempt_id,
                    expired_row.claimed_by,
                    expired_row.lease_generation,
                    recovery_action
                );

                recovered_count := recovered_count + 1;
            END LOOP;

            RETURN recovered_count;
        END
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.recover_expired_red_team_attempts(integer)
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.recover_expired_red_team_attempts(integer)
        FROM PUBLIC, agency_os_app
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION
            agency_os_private.recover_expired_red_team_attempts(integer)
        TO agency_os_worker
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing expired Red Team lease recovery "
        "would remove stale-worker fencing and durable recovery history."
    )
