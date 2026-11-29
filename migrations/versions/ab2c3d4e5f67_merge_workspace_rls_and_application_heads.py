"""Finalize the workspace-maintenance RLS restoration migration chain.

The restoration now descends from the complete application schema head, so all
tables referenced by its policies exist before it runs. This no-op successor
keeps the restoration release boundary explicit without creating another head.
"""
from typing import Sequence, Union

revision: str = "ab2c3d4e5f67"
down_revision: Union[str, Sequence[str], None] = "ab1c2d3e4f56"
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: removing the workspace-maintenance RLS "
        "release boundary would reintroduce the execution/maintenance policy gap."
    )
