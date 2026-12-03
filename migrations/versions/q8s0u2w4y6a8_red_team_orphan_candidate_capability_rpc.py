"""Verify the orphan candidate workspace foreign key remains installed.

The constraint is created with the candidate table in p6q8r0t2v4x6. This
forward guard intentionally does not recreate or replace the constraint.
"""
from alembic import op


revision = "q8s0u2w4y6a8"
down_revision = "r8s0t2v4x6z8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("""
        DO $block$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conname = 'fk_red_team_evidence_orphan_workspace_scope'
                  AND conrelid = 'public.red_team_evidence_orphan_candidates'::regclass
            ) THEN
                RAISE EXCEPTION 'orphan candidate workspace scope constraint is missing';
            END IF;
        END
        $block$
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: orphan candidate workspace integrity is "
        "part of the evidence-retention boundary."
    )
