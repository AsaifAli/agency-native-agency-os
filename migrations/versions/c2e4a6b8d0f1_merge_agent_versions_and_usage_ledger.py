"""Merge immutable Agent versions and provider usage evidence migrations.

Both revisions add independent OS-owned data boundaries. This no-op merge
preserves their schema histories and restores one Alembic upgrade target.
"""
from typing import Sequence, Union

revision: str = "c2e4a6b8d0f1"
down_revision: Union[str, Sequence[str], None] = (
    "a1c9e7b5d3f2",
    "f2a4c6e8b0d2",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
