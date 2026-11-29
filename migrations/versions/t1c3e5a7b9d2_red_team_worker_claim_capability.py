"""Add an isolated, lease-fenced Red Team attempt claim RPC.

The worker role receives no direct privileges on Red Team tables. This
migration only enables claims for already-queued attempts; it does not enable
scenario result writes or activate a campaign by itself.
"""
from alembic import op


revision = "t1c3e5a7b9d2"
down_revision = "s8b0d2f4a6c8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")
    op.execute("""
        ALTER TABLE public.red_team_scenario_attempts
        ADD COLUMN claimed_by varchar(160),
        ADD COLUMN lease_generation integer NOT NULL DEFAULT 0
            CHECK (lease_generation >= 0),
        ADD COLUMN lease_expires_at timestamptz
    """)
    op.execute("""
        CREATE TABLE agency_os_private.red_team_worker_capabilities (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            token_hash bytea NOT NULL UNIQUE,
            org_id varchar(36) NOT NULL,
            workspace_id varchar(36) NOT NULL,
            assessment_id varchar(36) NOT NULL,
            attempt_id varchar(36) NOT NULL,
            worker_id varchar(160) NOT NULL,
            lease_generation integer NOT NULL CHECK (lease_generation > 0),
            expires_at timestamptz NOT NULL,
            invalidated_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            CHECK (octet_length(token_hash) = 32),
            UNIQUE (attempt_id, lease_generation),
            FOREIGN KEY (org_id, workspace_id, assessment_id)
                REFERENCES public.red_team_assessments
                    (org_id, workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (org_id, workspace_id, attempt_id)
                REFERENCES public.red_team_scenario_attempts
                    (org_id, workspace_id, id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        ALTER TABLE agency_os_private.red_team_worker_capabilities
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON TABLE agency_os_private.red_team_worker_capabilities
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        CREATE INDEX red_team_attempts_claim_idx
        ON public.red_team_scenario_attempts
            (created_at, org_id, workspace_id, assessment_id)
        WHERE status = 'queued'
    """)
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

            SELECT attempt_row.*
            INTO selected_attempt
            FROM public.red_team_scenario_attempts AS attempt_row
            JOIN public.red_team_assessments AS assessment_row
              ON assessment_row.id = attempt_row.assessment_id
             AND assessment_row.org_id = attempt_row.org_id
             AND assessment_row.workspace_id = attempt_row.workspace_id
            WHERE attempt_row.status = 'queued'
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
              AND assessment_row.org_id = selected_attempt.org_id
              AND assessment_row.workspace_id = selected_attempt.workspace_id
            FOR UPDATE;

            IF NOT FOUND
               OR selected_assessment.status NOT IN ('queued', 'running')
               OR selected_assessment.expires_at <= clock_timestamp() THEN
                RETURN;
            END IF;

            issued_token := gen_random_bytes(32);
            next_generation := selected_attempt.lease_generation + 1;
            lease_deadline := clock_timestamp()
                + make_interval(secs => p_lease_seconds);

            UPDATE public.red_team_scenario_attempts
            SET status = 'claimed',
                claimed_by = p_worker_id,
                lease_generation = next_generation,
                lease_expires_at = lease_deadline,
                started_at = COALESCE(started_at, clock_timestamp())
            WHERE id = selected_attempt.id
              AND org_id = selected_attempt.org_id
              AND workspace_id = selected_attempt.workspace_id
              AND status = 'queued';

            IF NOT FOUND THEN
                RAISE EXCEPTION 'Red Team attempt claim lost its state fence'
                    USING ERRCODE = '40001';
            END IF;

            UPDATE public.red_team_assessments
            SET status = 'running',
                started_at = COALESCE(started_at, clock_timestamp())
            WHERE id = selected_assessment.id
              AND org_id = selected_assessment.org_id
              AND workspace_id = selected_assessment.workspace_id
              AND status IN ('queued', 'running');

            INSERT INTO agency_os_private.red_team_worker_capabilities (
                token_hash, org_id, workspace_id, assessment_id, attempt_id,
                worker_id, lease_generation, expires_at
            ) VALUES (
                sha256(issued_token),
                selected_attempt.org_id,
                selected_attempt.workspace_id,
                selected_attempt.assessment_id,
                selected_attempt.id,
                p_worker_id,
                next_generation,
                lease_deadline
            );

            RETURN QUERY SELECT
                issued_token,
                selected_attempt.org_id::text,
                selected_attempt.workspace_id::text,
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
        "Unsafe downgrade refused: removing Red Team worker claim fencing "
        "would remove a required authorization boundary."
    )
