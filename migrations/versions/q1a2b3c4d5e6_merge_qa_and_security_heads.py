"""Merge the QA feature chain with the existing identity and worker heads.

This no-op revision preserves both histories and restores one Alembic head.
"""
from typing import Sequence, Union

revision: str = "q1a2b3c4d5e6"
down_revision: Union[str, Sequence[str], None] = (
    "b7e1c3d5f902",
    "d1e3f5a7b9c2",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
