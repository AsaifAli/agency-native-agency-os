"""Merge artifact evidence and support/invoice schema heads.

This no-op revision preserves both migration histories and restores a single
linear Alembic head for subsequent schema changes.
"""
from typing import Sequence, Union

revision: str = "ad4f8b2c6e10"
down_revision: Union[str, Sequence[str], None] = (
    "a7c9e1b3d5f7",
    "ac3e7d9c1f52",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
