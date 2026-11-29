"""Merge support lifecycle and revenue qualification migration histories.

Revision ID: z8b2d4f6a1c3
Revises: a7c9e1b3d5f7, z7a1c9e3f5b2
"""
from typing import Sequence, Union

revision: str = "z8b2d4f6a1c3"
down_revision: Union[str, Sequence[str], None] = (
    "a7c9e1b3d5f7",
    "z7a1c9e3f5b2",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: migration histories are merged; use a reviewed "
        "forward migration rather than reopening divergent schema heads."
    )
