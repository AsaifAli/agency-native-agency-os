"""Join the independently repaired support and application schema heads.

The support integrity branch and the main application/audit branch were kept
separate while the historical dependency cycle was repaired. This schema-
neutral merge gives fresh installs and upgrades one deterministic target.
"""
from typing import Sequence, Union

revision: str = "d2e4f6a8b0c1"
down_revision: Union[str, Sequence[str], None] = (
    "a7c9e1b3d5f7",
    "c9e2a4b6d810",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: splitting the repaired support and "
        "application schema histories would reintroduce multiple heads."
    )
