"""Merge QA lifecycle and artifact metadata migration heads.

Revision ID: e1a2b3c4d5f6
Revises: d1e3f5a7b9c2, f0a1b2c3d4e5

This no-op revision preserves both feature migrations and restores a single
Alembic head for subsequent application schema changes.
"""
from typing import Sequence, Union

revision: str = "e1a2b3c4d5f6"
down_revision: Union[str, Sequence[str], None] = (
    "d1e3f5a7b9c2",
    "f0a1b2c3d4e5",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
