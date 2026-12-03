"""Avoid PostgreSQL's 255 limit for regex repetition bounds in evidence tokens."""
from alembic import op


revision = "k3l5m7n9p1r3"
down_revision = "j2k4m6n8p0q2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.index_red_team_evidence_objects()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        SET row_security = off
        AS $function$
        DECLARE
            evidence_reference text;
            parts text[];
            data_class_value text;
            scope_digest text;
        BEGIN
            IF NEW.status NOT IN ('passed', 'failed')
               OR NEW.evidence_references IS NULL
               OR jsonb_typeof(NEW.evidence_references::jsonb) <> 'array' THEN
                RETURN NEW;
            END IF;

            IF TG_OP = 'UPDATE' THEN
                IF OLD.evidence_references::jsonb IS NOT DISTINCT FROM NEW.evidence_references::jsonb
                   AND OLD.status = NEW.status THEN
                    RETURN NEW;
                END IF;
            END IF;

            SELECT assessment.data_class
            INTO data_class_value
            FROM public.red_team_assessments AS assessment
            WHERE assessment.id = NEW.assessment_id
              AND assessment.org_id = NEW.org_id
              AND assessment.workspace_id = NEW.workspace_id;

            IF NOT FOUND OR data_class_value NOT IN ('synthetic', 'public') THEN
                RAISE EXCEPTION 'Red Team evidence assessment scope is invalid'
                    USING ERRCODE = '22023';
            END IF;

            scope_digest := encode(sha256(convert_to(concat_ws(
                chr(31), NEW.org_id, NEW.workspace_id, NEW.assessment_id,
                NEW.id, NEW.scenario_id, data_class_value
            ), 'UTF8')), 'hex');

            FOR evidence_reference IN
                SELECT jsonb_array_elements_text(NEW.evidence_references::jsonb)
            LOOP
                parts := regexp_match(
                    evidence_reference,
                    '^evidence://([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/([A-Za-z0-9_-]+)/([a-f0-9]{64})/([1-9][0-9]{0,4})$'
                );
                IF parts IS NULL
                   OR length(parts[2]) NOT BETWEEN 1 AND 342
                   OR parts[4]::integer NOT BETWEEN 1 AND 65536 THEN
                    RAISE EXCEPTION 'invalid exact Red Team evidence reference'
                        USING ERRCODE = '22023';
                END IF;

                INSERT INTO public.red_team_evidence_objects (
                    id, org_id, workspace_id, assessment_id, attempt_id,
                    scenario_id, data_class, scope_sha256,
                    artifact_id, object_version_token, sha256, byte_size,
                    reference, status, legal_hold, last_verified_at,
                    last_reconciled_at, last_error_code, created_at, updated_at
                ) VALUES (
                    gen_random_uuid()::text,
                    NEW.org_id, NEW.workspace_id, NEW.assessment_id, NEW.id,
                    NEW.scenario_id, data_class_value, scope_digest,
                    parts[1], parts[2], parts[3], parts[4]::integer,
                    evidence_reference, 'verified', false, clock_timestamp(),
                    NULL, NULL, clock_timestamp(), clock_timestamp()
                )
                ON CONFLICT (org_id, workspace_id, reference) DO NOTHING;
            END LOOP;
            RETURN NEW;
        END
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.index_red_team_evidence_objects()
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION agency_os_private.index_red_team_evidence_objects()
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: the previous evidence trigger uses a "
        "PostgreSQL regex repetition bound larger than the supported limit."
    )
