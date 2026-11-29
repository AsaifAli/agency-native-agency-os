"""Merge the workspace-maintenance RLS restoration with the application head.

The restoration is intentionally a forward-only migration on the existing
worker-capability ancestry. This no-op merge preserves the existing main
application head while ensuring fresh installs and upgrades have one target.
"""
from typing import Sequence, Union

revision: str = "ab2c3d4e5f67"
down_revision: Union[str, Sequence[str], None] = (
    "ab1c2d3e4f56",
    "c1d2e3f4a5b6",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: splitting the workspace-maintenance RLS "
        "restoration from the application migration history would restore "
        "multiple Alembic heads."
    )
