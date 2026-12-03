"""Converge concurrent equivalent Vault/Red Team merge revisions.

Two independent commits added the same no-op merge with the same parent
revisions. This final forward-only merge preserves both commit histories and
restores the single Alembic head invariant without changing schema state.
"""
from typing import Sequence, Union

revision: str = "d4f6a8c0e2b4"
down_revision: Union[str, Sequence[str], None] = (
    "c3d5e7f9a1b2",
    "c3e7a9b1d5f2",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: concurrent migration merge history is "
        "preserved; use a reviewed forward migration."
    )
