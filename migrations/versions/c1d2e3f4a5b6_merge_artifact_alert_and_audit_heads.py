"""Merge artifact-worker, workspace-learning, and audit-chain migration heads.

This no-op revision restores one deterministic Alembic upgrade target after
resolving the duplicate historical revision identifier.
"""
from typing import Sequence, Union


revision: str = "c1d2e3f4a5b6"
down_revision: Union[str, Sequence[str], None] = (
    "b0c1d2e3f4a5",
    "b1c2d3e4f5a6",
    "d0a1b2c3d4e5",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: splitting the merged artifact, workspace "
        "learning, and audit-chain migration histories would restore multiple heads."
    )
