"""Enforce workspace integrity for durable Red Team orphan candidates."""

from alembic import op


revision = "q8s0u2w4y6a8"
down_revision = "r8s0t2v4x6z8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_foreign_key(
        "fk_red_team_evidence_orphan_workspace_scope",
        "red_team_evidence_orphan_candidates",
        "workspaces",
        ["org_id", "workspace_id"],
        ["org_id", "id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: orphan candidate workspace integrity is "
        "part of the evidence-retention boundary."
    )
