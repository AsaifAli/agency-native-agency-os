"""Merge the independent Vault cleanup and Red Team worker-scope migration heads.

Both revisions are additive and operate on separate tables/functions. This
forward-only merge preserves both histories and gives deployments one head.
"""
from typing import Sequence, Union

revision: str = "c3d5e7f9a1b2"
down_revision: Union[str, Sequence[str], None] = (
    "b2e6f8a0c4d1",
    "n7p9r1t3v5x7",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: merged migration history must remain "
        "linearized; use a reviewed forward migration."
    )
