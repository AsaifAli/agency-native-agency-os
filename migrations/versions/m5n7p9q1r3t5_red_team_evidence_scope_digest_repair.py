"""Recompute legacy Red Team evidence scope digests and require re-verification."""
from alembic import op

revision = "m5n7p9q1r3t5"
down_revision = "l4m6n8p0q2s4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # Older deployments may have created the durable index before scenario_id
    # was added. Rebind every row to the canonical current scope. Previously
    # verified rows whose binding changes become unverified until exact-object
    # reconciliation succeeds; release clearance therefore fails closed.
    op.execute("""
        WITH expected AS (
            SELECT
                evidence.id,
                attempt.scenario_id AS expected_scenario_id,
                encode(sha256(convert_to(concat_ws(
                    chr(31),
                    evidence.org_id,
                    evidence.workspace_id,
                    evidence.assessment_id,
                    evidence.attempt_id,
                    attempt.scenario_id,
                    evidence.data_class
                ), 'UTF8')), 'hex') AS expected_scope_sha256,
                (
                    evidence.scenario_id IS DISTINCT FROM attempt.scenario_id
                    OR evidence.scope_sha256 IS DISTINCT FROM encode(sha256(convert_to(concat_ws(
                        chr(31),
                        evidence.org_id,
                        evidence.workspace_id,
                        evidence.assessment_id,
                        evidence.attempt_id,
                        attempt.scenario_id,
                        evidence.data_class
                    ), 'UTF8')), 'hex')
                ) AS scope_mismatch
            FROM public.red_team_evidence_objects AS evidence
            JOIN public.red_team_scenario_attempts AS attempt
              ON attempt.org_id = evidence.org_id
             AND attempt.workspace_id = evidence.workspace_id
             AND attempt.assessment_id = evidence.assessment_id
             AND attempt.id = evidence.attempt_id
        )
        UPDATE public.red_team_evidence_objects AS evidence
        SET scenario_id = expected.expected_scenario_id,
            scope_sha256 = expected.expected_scope_sha256,
            status = CASE
                WHEN expected.scope_mismatch AND evidence.status = 'verified'
                    THEN 'unverified'
                ELSE evidence.status
            END,
            last_error_code = CASE
                WHEN expected.scope_mismatch AND evidence.status = 'verified'
                    THEN 'EVIDENCE_SCOPE_REPAIRED_REVERIFY_REQUIRED'
                ELSE evidence.last_error_code
            END,
            last_verified_at = CASE
                WHEN expected.scope_mismatch THEN NULL
                ELSE evidence.last_verified_at
            END,
            last_reconciled_at = CASE
                WHEN expected.scope_mismatch THEN NULL
                ELSE evidence.last_reconciled_at
            END,
            updated_at = CASE
                WHEN expected.scope_mismatch THEN clock_timestamp()
                ELSE evidence.updated_at
            END
        FROM expected
        WHERE evidence.id = expected.id
          AND expected.scope_mismatch
    """)

    op.execute("""
        DO $migration$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM public.red_team_evidence_objects AS evidence
                JOIN public.red_team_scenario_attempts AS attempt
                  ON attempt.org_id = evidence.org_id
                 AND attempt.workspace_id = evidence.workspace_id
                 AND attempt.assessment_id = evidence.assessment_id
                 AND attempt.id = evidence.attempt_id
                WHERE evidence.scenario_id IS DISTINCT FROM attempt.scenario_id
                   OR evidence.scope_sha256 IS DISTINCT FROM encode(sha256(convert_to(concat_ws(
                        chr(31),
                        evidence.org_id,
                        evidence.workspace_id,
                        evidence.assessment_id,
                        evidence.attempt_id,
                        attempt.scenario_id,
                        evidence.data_class
                   ), 'UTF8')), 'hex')
            ) THEN
                RAISE EXCEPTION
                    'Red Team evidence scope digest repair incomplete; refusing migration';
            END IF;
        END;
        $migration$
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: restoring the legacy evidence scope digest "
        "would invalidate tenant and scenario binding."
    )
