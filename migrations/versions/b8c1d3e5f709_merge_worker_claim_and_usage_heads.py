"""Merge worker claim reconciliation with the existing usage/agent migration head.

This no-op revision joins the independently developed worker capability and
agent/usage histories so the repository retains one Alembic upgrade target.
"""
from typing import Sequence, Union

revision: str = "b8c1d3e5f709"
down_revision: Union[str, Sequence[str], None] = (
    "a7c2e4f6b8d0",
    "c2e4a6b8d0f1",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
