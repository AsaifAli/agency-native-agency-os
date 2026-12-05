"""Repair scenario_id on evidence indexes created by earlier schema versions."""
from alembic import op


revision = "l4m6n8p0q2s4"
down_revision = "k3l5m7n9p1r3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # The original evidence-index migration was amended after some databases
    # had already applied it. Additive repair is required because Alembic will
    # not rerun an applied revision when its source changes.
    op.execute("""
        ALTER TABLE public.red_team_evidence_objects
        ADD COLUMN IF NOT EXISTS scenario_id varchar(120)
    """)
    op.execute("""
        UPDATE public.red_team_evidence_objects AS evidence
        SET scenario_id = attempt.scenario_id
        FROM public.red_team_scenario_attempts AS attempt
        WHERE evidence.org_id = attempt.org_id
          AND evidence.workspace_id = attempt.workspace_id
          AND evidence.assessment_id = attempt.assessment_id
          AND evidence.attempt_id = attempt.id
          AND evidence.scenario_id IS NULL
    """)
    op.execute("""
        DO $migration$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM public.red_team_evidence_objects
                WHERE scenario_id IS NULL
            ) THEN
                RAISE EXCEPTION
                    'Red Team evidence scenario_id backfill incomplete; refusing migration';
            END IF;
        END;
        $migration$
    """)
    op.execute("""
        ALTER TABLE public.red_team_evidence_objects
        ALTER COLUMN scenario_id SET NOT NULL
    """)
    op.execute("""
        DO $migration$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conname = 'ck_red_team_evidence_scenario_id_length'
                  AND conrelid = 'public.red_team_evidence_objects'::regclass
            ) THEN
                ALTER TABLE public.red_team_evidence_objects
                ADD CONSTRAINT ck_red_team_evidence_scenario_id_length
                CHECK (length(scenario_id) BETWEEN 1 AND 120);
            END IF;
        END;
        $migration$
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: scenario_id is required to preserve the "
        "assessment and scenario scope of durable evidence records."
    )
