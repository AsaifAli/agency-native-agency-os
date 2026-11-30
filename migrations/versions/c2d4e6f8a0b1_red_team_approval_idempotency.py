"""Make Red Team assessment creation unique per founder approval.

Revision ID: c2d4e6f8a0b1
Revises: p5c7e9a1b3d5
"""
from alembic import op

revision = "c2d4e6f8a0b1"
down_revision = "p5c7e9a1b3d5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_red_team_assessment_approval",
        "red_team_assessments",
        ["org_id", "workspace_id", "approval_id"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_red_team_assessment_approval",
        "red_team_assessments",
        type_="unique",
    )
