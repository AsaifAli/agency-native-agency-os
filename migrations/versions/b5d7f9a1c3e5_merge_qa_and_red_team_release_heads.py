"""Merge QA ownership and Red Team release governance migration heads.

Revision ID: b5d7f9a1c3e5
Revises: a0b2c4d6e8f1, f4a6c8d0e2b3
"""
from typing import Sequence, Union

revision: str = "b5d7f9a1c3e5"
down_revision: Union[str, Sequence[str], None] = (
    "a0b2c4d6e8f1",
    "f4a6c8d0e2b3",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
