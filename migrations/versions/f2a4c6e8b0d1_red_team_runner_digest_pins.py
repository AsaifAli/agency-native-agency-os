"""Persist signed Red Team runner attestations atomically with attempt completion."""
from alembic import op


revision = "f2a4c6e8b0d1"
down_revision = "v9e1c3a5b7d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.complete_red_team_attempt_with_attestation(
            p_token bytea,
            p_result jsonb,
            p_evidence_references jsonb,
            p_findings jsonb,
            p_attestation jsonb
        )
        RETURNS boolean
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            active_attempt_id varchar(36);
            active_org_id varchar(36);
            active_workspace_id varchar(36);
            completed boolean;
            payload jsonb;
        BEGIN
            IF session_user <> 'agency_os_worker'
               OR p_token IS NULL OR octet_length(p_token) <> 32
               OR p_attestation IS NULL
               OR jsonb_typeof(p_attestation) <> 'object'
               OR p_attestation - ARRAY['payload', 'signature_b64'] <> '{}'::jsonb
               OR NOT (p_attestation ?& ARRAY['payload', 'signature_b64'])
               OR jsonb_typeof(p_attestation->'payload') <> 'object'
               OR jsonb_typeof(p_attestation->'signature_b64') <> 'string'
               OR length(p_attestation->>'signature_b64') <> 88
               OR (p_attestation->>'signature_b64') !~ '^[A-Za-z0-9+/]{86}==$'
               OR octet_length(p_attestation::text) > 4096 THEN
                RAISE EXCEPTION 'invalid Red Team runner attestation envelope'
                    USING ERRCODE = '22023';
            END IF;

            payload := p_attestation->'payload';
            IF payload - ARRAY[
                'schema_version', 'runner_id', 'key_id', 'org_id',
                'workspace_id', 'assessment_id', 'attempt_id', 'scenario_id',
                'attempt_number', 'target_asset_ref', 'commit_sha',
                'environment', 'data_class', 'pack_version', 'outcome',
                'passed', 'evidence_references', 'execution_started_at',
                'execution_finished_at', 'runner_image_digest',
                'toolchain_digest'
            ] <> '{}'::jsonb
               OR NOT (payload ?& ARRAY[
                'schema_version', 'runner_id', 'key_id', 'org_id',
                'workspace_id', 'assessment_id', 'attempt_id', 'scenario_id',
                'attempt_number', 'target_asset_ref', 'commit_sha',
                'environment', 'data_class', 'pack_version', 'outcome',
                'passed', 'evidence_references', 'execution_started_at',
                'execution_finished_at', 'runner_image_digest',
                'toolchain_digest'
            ])
               OR jsonb_typeof(payload->'schema_version') <> 'number'
               OR jsonb_typeof(payload->'runner_id') <> 'string'
               OR jsonb_typeof(payload->'key_id') <> 'string'
               OR jsonb_typeof(payload->'attempt_number') <> 'number'
               OR jsonb_typeof(payload->'evidence_references') <> 'array'
               OR jsonb_typeof(payload->'execution_started_at') <> 'string'
               OR jsonb_typeof(payload->'execution_finished_at') <> 'string'
               OR jsonb_typeof(payload->'runner_image_digest') <> 'string'
               OR jsonb_typeof(payload->'toolchain_digest') <> 'string'
               OR payload->>'runner_image_digest' !~ '^sha256:[0-9a-f]{64}
                RAISE EXCEPTION 'invalid Red Team runner attestation payload'
                    USING ERRCODE = '22023';
            END IF;

            SELECT capability.attempt_id, capability.org_id, capability.workspace_id
            INTO active_attempt_id, active_org_id, active_workspace_id
            FROM agency_os_private.red_team_worker_capabilities AS capability
            WHERE capability.token_hash = sha256(p_token)
              AND capability.invalidated_at IS NULL
              AND capability.expires_at > clock_timestamp();

            IF NOT FOUND THEN
                RETURN false;
            END IF;

            -- The existing hardened completion function owns lease fencing,
            -- workspace capability checks, evidence validation, finding creation
            -- and audit. The wrapper only persists the additional signed envelope.
            completed := agency_os_private.complete_red_team_attempt(
                p_token, p_result, p_evidence_references, p_findings
            );
            IF NOT completed THEN
                RETURN false;
            END IF;

            UPDATE public.red_team_scenario_attempts
            SET result = (
                result::jsonb
                || jsonb_build_object('runner_attestation', p_attestation)
            )::json
            WHERE id = active_attempt_id
              AND org_id = active_org_id
              AND workspace_id = active_workspace_id
              AND status IN ('passed', 'failed');

            IF NOT FOUND THEN
                RAISE EXCEPTION 'Red Team runner attestation could not be attached to completed attempt'
                    USING ERRCODE = '40001';
            END IF;
            RETURN true;
        END;
        $function$;
    """)
    op.execute("""
        ALTER FUNCTION
            agency_os_private.complete_red_team_attempt_with_attestation(
                bytea, jsonb, jsonb, jsonb, jsonb
            ) OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.complete_red_team_attempt_with_attestation(
                bytea, jsonb, jsonb, jsonb, jsonb
            ) FROM PUBLIC, agency_os_app
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION
            agency_os_private.complete_red_team_attempt_with_attestation(
                bytea, jsonb, jsonb, jsonb, jsonb
            ) TO agency_os_worker
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: runner attestations are release-governance evidence."
    )

               OR payload->>'toolchain_digest' !~ '^sha256:[0-9a-f]{64}
                RAISE EXCEPTION 'invalid Red Team runner attestation payload'
                    USING ERRCODE = '22023';
            END IF;

            SELECT capability.attempt_id, capability.org_id, capability.workspace_id
            INTO active_attempt_id, active_org_id, active_workspace_id
            FROM agency_os_private.red_team_worker_capabilities AS capability
            WHERE capability.token_hash = sha256(p_token)
              AND capability.invalidated_at IS NULL
              AND capability.expires_at > clock_timestamp();

            IF NOT FOUND THEN
                RETURN false;
            END IF;

            -- The existing hardened completion function owns lease fencing,
            -- workspace capability checks, evidence validation, finding creation
            -- and audit. The wrapper only persists the additional signed envelope.
            completed := agency_os_private.complete_red_team_attempt(
                p_token, p_result, p_evidence_references, p_findings
            );
            IF NOT completed THEN
                RETURN false;
            END IF;

            UPDATE public.red_team_scenario_attempts
            SET result = (
                result::jsonb
                || jsonb_build_object('runner_attestation', p_attestation)
            )::json
            WHERE id = active_attempt_id
              AND org_id = active_org_id
              AND workspace_id = active_workspace_id
              AND status IN ('passed', 'failed');

            IF NOT FOUND THEN
                RAISE EXCEPTION 'Red Team runner attestation could not be attached to completed attempt'
                    USING ERRCODE = '40001';
            END IF;
            RETURN true;
        END;
        $function$;
    """)
    op.execute("""
        ALTER FUNCTION
            agency_os_private.complete_red_team_attempt_with_attestation(
                bytea, jsonb, jsonb, jsonb, jsonb
            ) OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.complete_red_team_attempt_with_attestation(
                bytea, jsonb, jsonb, jsonb, jsonb
            ) FROM PUBLIC, agency_os_app
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION
            agency_os_private.complete_red_team_attempt_with_attestation(
                bytea, jsonb, jsonb, jsonb, jsonb
            ) TO agency_os_worker
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: runner attestations are release-governance evidence."
    )
 THEN
                RAISE EXCEPTION 'invalid Red Team runner attestation payload'
                    USING ERRCODE = '22023';
            END IF;

            SELECT capability.attempt_id, capability.org_id, capability.workspace_id
            INTO active_attempt_id, active_org_id, active_workspace_id
            FROM agency_os_private.red_team_worker_capabilities AS capability
            WHERE capability.token_hash = sha256(p_token)
              AND capability.invalidated_at IS NULL
              AND capability.expires_at > clock_timestamp();

            IF NOT FOUND THEN
                RETURN false;
            END IF;

            -- The existing hardened completion function owns lease fencing,
            -- workspace capability checks, evidence validation, finding creation
            -- and audit. The wrapper only persists the additional signed envelope.
            completed := agency_os_private.complete_red_team_attempt(
                p_token, p_result, p_evidence_references, p_findings
            );
            IF NOT completed THEN
                RETURN false;
            END IF;

            UPDATE public.red_team_scenario_attempts
            SET result = (
                result::jsonb
                || jsonb_build_object('runner_attestation', p_attestation)
            )::json
            WHERE id = active_attempt_id
              AND org_id = active_org_id
              AND workspace_id = active_workspace_id
              AND status IN ('passed', 'failed');

            IF NOT FOUND THEN
                RAISE EXCEPTION 'Red Team runner attestation could not be attached to completed attempt'
                    USING ERRCODE = '40001';
            END IF;
            RETURN true;
        END;
        $function$;
    """)
    op.execute("""
        ALTER FUNCTION
            agency_os_private.complete_red_team_attempt_with_attestation(
                bytea, jsonb, jsonb, jsonb, jsonb
            ) OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.complete_red_team_attempt_with_attestation(
                bytea, jsonb, jsonb, jsonb, jsonb
            ) FROM PUBLIC, agency_os_app
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION
            agency_os_private.complete_red_team_attempt_with_attestation(
                bytea, jsonb, jsonb, jsonb, jsonb
            ) TO agency_os_worker
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: runner attestations are release-governance evidence."
    )
