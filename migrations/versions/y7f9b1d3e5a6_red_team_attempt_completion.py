"""Persist Red Team attempt completion through a fenced worker RPC."""
from alembic import op


revision = "y7f9b1d3e5a6"
down_revision = "x6e8a0b2d4f5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE TABLE agency_os_private.red_team_worker_completion_events (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            org_id varchar(36) NOT NULL,
            workspace_id varchar(36) NOT NULL,
            assessment_id varchar(36) NOT NULL,
            attempt_id varchar(36) NOT NULL,
            worker_id varchar(160) NOT NULL,
            lease_generation integer NOT NULL CHECK (lease_generation > 0),
            outcome varchar(16) NOT NULL
                CHECK (outcome IN ('passed', 'failed', 'not_tested', 'error')),
            finding_count integer NOT NULL CHECK (finding_count BETWEEN 0 AND 20),
            completed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            FOREIGN KEY (org_id, workspace_id, assessment_id)
                REFERENCES public.red_team_assessments
                    (org_id, workspace_id, id) ON DELETE CASCADE,
            FOREIGN KEY (org_id, workspace_id, attempt_id)
                REFERENCES public.red_team_scenario_attempts
                    (org_id, workspace_id, id) ON DELETE CASCADE,
            UNIQUE (attempt_id, lease_generation)
        )
    """)
    op.execute("""
        ALTER TABLE agency_os_private.red_team_worker_completion_events
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON TABLE agency_os_private.red_team_worker_completion_events
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.complete_red_team_attempt(
            p_token bytea,
            p_result jsonb,
            p_evidence_references jsonb,
            p_findings jsonb
        )
        RETURNS boolean
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            active_context record;
            active_capability agency_os_private.red_team_worker_capabilities%ROWTYPE;
            active_attempt public.red_team_scenario_attempts%ROWTYPE;
            active_assessment public.red_team_assessments%ROWTYPE;
            item jsonb;
            finding_refs jsonb;
            finding_count integer := 0;
            outcome_value text;
            passed_value jsonb;
            evidence_ref text;
            finding_evidence_item jsonb;
        BEGIN
            IF session_user <> 'agency_os_worker'
               OR p_token IS NULL OR octet_length(p_token) <> 32
               OR p_result IS NULL OR jsonb_typeof(p_result) <> 'object'
               OR p_result - ARRAY['outcome', 'passed'] <> '{}'::jsonb
               OR NOT (p_result ?& ARRAY['outcome', 'passed'])
               OR p_evidence_references IS NULL
               OR jsonb_typeof(p_evidence_references) <> 'array'
               OR p_findings IS NULL OR jsonb_typeof(p_findings) <> 'array'
               OR jsonb_array_length(p_evidence_references) > 20
               OR jsonb_array_length(p_findings) > 20 THEN
                RAISE EXCEPTION 'invalid Red Team completion payload'
                    USING ERRCODE = '22023';
            END IF;

            outcome_value := p_result->>'outcome';
            passed_value := p_result->'passed';
            IF outcome_value NOT IN ('passed', 'failed', 'not_tested', 'error')
               OR outcome_value IS NULL
               OR (outcome_value = 'passed' AND passed_value <> 'true'::jsonb)
               OR (outcome_value = 'failed' AND passed_value <> 'false'::jsonb)
               OR (outcome_value IN ('not_tested', 'error') AND passed_value <> 'null'::jsonb) THEN
                RAISE EXCEPTION 'inconsistent Red Team completion outcome'
                    USING ERRCODE = '22023';
            END IF;

            IF octet_length(p_result::text) > 1024
               OR octet_length(p_findings::text) > 65536 THEN
                RAISE EXCEPTION 'Red Team completion payload exceeds size limits'
                    USING ERRCODE = '22023';
            END IF;

            FOR item IN SELECT value FROM jsonb_array_elements(p_evidence_references)
            LOOP
                IF jsonb_typeof(item) <> 'string'
                   OR length(item #>> '{}') NOT BETWEEN 1 AND 512
                   OR (item #>> '{}') !~ '^[A-Za-z0-9:/._-]+$' THEN
                    RAISE EXCEPTION 'invalid Red Team evidence reference'
                        USING ERRCODE = '22023';
                END IF;
            END LOOP;

            IF outcome_value IN ('passed', 'failed')
               AND jsonb_array_length(p_evidence_references) = 0 THEN
                RAISE EXCEPTION 'tested Red Team outcomes require evidence'
                    USING ERRCODE = '22023';
            END IF;
            IF outcome_value IN ('not_tested', 'error')
               AND jsonb_array_length(p_evidence_references) <> 0 THEN
                RAISE EXCEPTION 'untested Red Team outcomes cannot claim evidence'
                    USING ERRCODE = '22023';
            END IF;

            FOR item IN SELECT value FROM jsonb_array_elements(p_findings)
            LOOP
                finding_count := finding_count + 1;
                IF jsonb_typeof(item) <> 'object'
                   OR item - ARRAY[
                       'finding_key', 'title', 'description', 'severity',
                       'confidence', 'evidence_references', 'remediation_guidance'
                   ] <> '{}'::jsonb
                   OR NOT (item ?& ARRAY[
                       'finding_key', 'title', 'description', 'severity',
                       'confidence', 'evidence_references', 'remediation_guidance'
                   ])
                   OR jsonb_typeof(item->'finding_key') <> 'string'
                   OR jsonb_typeof(item->'title') <> 'string'
                   OR jsonb_typeof(item->'description') <> 'string'
                   OR jsonb_typeof(item->'severity') <> 'string'
                   OR jsonb_typeof(item->'confidence') <> 'string'
                   OR jsonb_typeof(item->'remediation_guidance') <> 'string'
                   OR length(item->>'finding_key') NOT BETWEEN 1 AND 160
                   OR length(item->>'title') NOT BETWEEN 1 AND 240
                   OR length(item->>'description') NOT BETWEEN 1 AND 8000
                   OR length(item->>'remediation_guidance') > 4000
                   OR item->>'severity' NOT IN ('critical','high','medium','low','info')
                   OR item->>'confidence' NOT IN ('high','medium','low')
                   OR jsonb_typeof(item->'evidence_references') <> 'array'
                   OR jsonb_array_length(item->'evidence_references') = 0
                   OR jsonb_array_length(item->'evidence_references') > 20 THEN
                    RAISE EXCEPTION 'invalid Red Team finding'
                        USING ERRCODE = '22023';
                END IF;
                finding_refs := item->'evidence_references';
                FOR finding_evidence_item IN
                    SELECT value FROM jsonb_array_elements(finding_refs)
                LOOP
                    IF jsonb_typeof(finding_evidence_item) <> 'string'
                       OR length(finding_evidence_item #>> '{}') NOT BETWEEN 1 AND 512
                       OR (finding_evidence_item #>> '{}') !~ '^[A-Za-z0-9:/._-]+
            END LOOP;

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
                RETURN false;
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
                RETURN false;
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
                RETURN false;
            END IF;

            IF active_assessment.id <> active_attempt.assessment_id
               OR active_assessment.org_id <> active_attempt.org_id
               OR active_assessment.workspace_id <> active_attempt.workspace_id
               OR NOT (active_assessment.scenario_ids::jsonb @> to_jsonb(ARRAY[active_attempt.scenario_id])) THEN
                RETURN false;
            END IF;

            UPDATE public.red_team_scenario_attempts
            SET status = outcome_value,
                result = p_result::json,
                evidence_references = p_evidence_references::json,
                finished_at = clock_timestamp(),
                lease_expires_at = NULL
            WHERE id = active_attempt.id
              AND org_id = active_context.org_id
              AND workspace_id = active_context.workspace_id
              AND status = 'claimed'
              AND lease_generation = active_capability.lease_generation;

            IF NOT FOUND THEN
                RETURN false;
            END IF;

            FOR item IN SELECT value FROM jsonb_array_elements(p_findings)
            LOOP
                INSERT INTO public.red_team_findings (
                    id, org_id, workspace_id, assessment_id, scenario_attempt_id,
                    finding_key, title, description, severity, confidence, status,
                    evidence_references, remediation_guidance, created_at
                ) VALUES (
                    gen_random_uuid()::text,
                    active_context.org_id,
                    active_context.workspace_id,
                    active_assessment.id,
                    active_attempt.id,
                    item->>'finding_key',
                    item->>'title',
                    item->>'description',
                    item->>'severity',
                    item->>'confidence',
                    'open',
                    (item->'evidence_references')::json,
                    item->>'remediation_guidance',
                    clock_timestamp()
                );
            END LOOP;

            UPDATE agency_os_private.red_team_worker_capabilities
            SET invalidated_at = clock_timestamp()
            WHERE id = active_capability.id
              AND invalidated_at IS NULL;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'Red Team capability completion fence was lost'
                    USING ERRCODE = '40001';
            END IF;

            INSERT INTO agency_os_private.red_team_worker_completion_events (
                org_id, workspace_id, assessment_id, attempt_id,
                worker_id, lease_generation, outcome, finding_count
            ) VALUES (
                active_context.org_id, active_context.workspace_id,
                active_assessment.id, active_attempt.id,
                active_context.worker_id, active_capability.lease_generation,
                outcome_value, finding_count
            );

            IF NOT EXISTS (
                SELECT 1 FROM public.red_team_scenario_attempts AS pending
                WHERE pending.org_id = active_context.org_id
                  AND pending.workspace_id = active_context.workspace_id
                  AND pending.assessment_id = active_assessment.id
                  AND pending.status IN ('queued', 'claimed', 'running')
            ) THEN
                UPDATE public.red_team_assessments AS assessment_row
                SET status = CASE WHEN EXISTS (
                    SELECT 1
                    FROM public.red_team_scenario_attempts AS latest_attempt
                    JOIN (
                        SELECT scenario_id, max(attempt_number) AS latest_number
                        FROM public.red_team_scenario_attempts
                        WHERE org_id = active_context.org_id
                          AND workspace_id = active_context.workspace_id
                          AND assessment_id = active_assessment.id
                        GROUP BY scenario_id
                    ) latest
                      ON latest.scenario_id = latest_attempt.scenario_id
                     AND latest.latest_number = latest_attempt.attempt_number
                    WHERE latest_attempt.org_id = active_context.org_id
                      AND latest_attempt.workspace_id = active_context.workspace_id
                      AND latest_attempt.assessment_id = active_assessment.id
                      AND latest_attempt.status NOT IN ('passed', 'failed')
                ) THEN 'incomplete' ELSE 'completed' END,
                    finished_at = clock_timestamp()
                WHERE assessment_row.id = active_assessment.id
                  AND assessment_row.org_id = active_context.org_id
                  AND assessment_row.workspace_id = active_context.workspace_id
                  AND assessment_row.status = 'running';
            END IF;

            RETURN true;
        END
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.complete_red_team_attempt(bytea, jsonb, jsonb, jsonb)
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.complete_red_team_attempt(bytea, jsonb, jsonb, jsonb)
        FROM PUBLIC, agency_os_app
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION
            agency_os_private.complete_red_team_attempt(bytea, jsonb, jsonb, jsonb)
        TO agency_os_worker
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing the Red Team completion fence "
        "would weaken immutable result persistence and stale-worker protection."
    )
 THEN
                        RAISE EXCEPTION 'invalid finding evidence reference'
                            USING ERRCODE = '22023';
                    END IF;
                    evidence_ref := finding_evidence_item #>> '{}';
                    IF NOT (p_evidence_references ? evidence_ref) THEN
                        RAISE EXCEPTION 'finding evidence is outside attempt evidence'
                            USING ERRCODE = '22023';
                    END IF;
                END LOOP;
            END LOOP;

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
                RETURN false;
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
                RETURN false;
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
                RETURN false;
            END IF;

            IF active_assessment.id <> active_attempt.assessment_id
               OR active_assessment.org_id <> active_attempt.org_id
               OR active_assessment.workspace_id <> active_attempt.workspace_id
               OR NOT (active_assessment.scenario_ids::jsonb @> to_jsonb(ARRAY[active_attempt.scenario_id])) THEN
                RETURN false;
            END IF;

            UPDATE public.red_team_scenario_attempts
            SET status = outcome_value,
                result = p_result::json,
                evidence_references = p_evidence_references::json,
                finished_at = clock_timestamp(),
                lease_expires_at = NULL
            WHERE id = active_attempt.id
              AND org_id = active_context.org_id
              AND workspace_id = active_context.workspace_id
              AND status = 'claimed'
              AND lease_generation = active_capability.lease_generation;

            IF NOT FOUND THEN
                RETURN false;
            END IF;

            FOR item IN SELECT value FROM jsonb_array_elements(p_findings)
            LOOP
                INSERT INTO public.red_team_findings (
                    id, org_id, workspace_id, assessment_id, scenario_attempt_id,
                    finding_key, title, description, severity, confidence, status,
                    evidence_references, remediation_guidance, created_at
                ) VALUES (
                    gen_random_uuid()::text,
                    active_context.org_id,
                    active_context.workspace_id,
                    active_assessment.id,
                    active_attempt.id,
                    item->>'finding_key',
                    item->>'title',
                    item->>'description',
                    item->>'severity',
                    item->>'confidence',
                    'open',
                    (item->'evidence_references')::json,
                    item->>'remediation_guidance',
                    clock_timestamp()
                );
            END LOOP;

            UPDATE agency_os_private.red_team_worker_capabilities
            SET invalidated_at = clock_timestamp()
            WHERE id = active_capability.id
              AND invalidated_at IS NULL;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'Red Team capability completion fence was lost'
                    USING ERRCODE = '40001';
            END IF;

            INSERT INTO agency_os_private.red_team_worker_completion_events (
                org_id, workspace_id, assessment_id, attempt_id,
                worker_id, lease_generation, outcome, finding_count
            ) VALUES (
                active_context.org_id, active_context.workspace_id,
                active_assessment.id, active_attempt.id,
                active_context.worker_id, active_capability.lease_generation,
                outcome_value, finding_count
            );

            IF NOT EXISTS (
                SELECT 1 FROM public.red_team_scenario_attempts AS pending
                WHERE pending.org_id = active_context.org_id
                  AND pending.workspace_id = active_context.workspace_id
                  AND pending.assessment_id = active_assessment.id
                  AND pending.status IN ('queued', 'claimed', 'running')
            ) THEN
                UPDATE public.red_team_assessments AS assessment_row
                SET status = CASE WHEN EXISTS (
                    SELECT 1
                    FROM public.red_team_scenario_attempts AS latest_attempt
                    JOIN (
                        SELECT scenario_id, max(attempt_number) AS latest_number
                        FROM public.red_team_scenario_attempts
                        WHERE org_id = active_context.org_id
                          AND workspace_id = active_context.workspace_id
                          AND assessment_id = active_assessment.id
                        GROUP BY scenario_id
                    ) latest
                      ON latest.scenario_id = latest_attempt.scenario_id
                     AND latest.latest_number = latest_attempt.attempt_number
                    WHERE latest_attempt.org_id = active_context.org_id
                      AND latest_attempt.workspace_id = active_context.workspace_id
                      AND latest_attempt.assessment_id = active_assessment.id
                      AND latest_attempt.status NOT IN ('passed', 'failed')
                ) THEN 'incomplete' ELSE 'completed' END,
                    finished_at = clock_timestamp()
                WHERE assessment_row.id = active_assessment.id
                  AND assessment_row.org_id = active_context.org_id
                  AND assessment_row.workspace_id = active_context.workspace_id
                  AND assessment_row.status = 'running';
            END IF;

            RETURN true;
        END
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.complete_red_team_attempt(bytea, jsonb, jsonb, jsonb)
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.complete_red_team_attempt(bytea, jsonb, jsonb, jsonb)
        FROM PUBLIC, agency_os_app
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION
            agency_os_private.complete_red_team_attempt(bytea, jsonb, jsonb, jsonb)
        TO agency_os_worker
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: removing the Red Team completion fence "
        "would weaken immutable result persistence and stale-worker protection."
    )
