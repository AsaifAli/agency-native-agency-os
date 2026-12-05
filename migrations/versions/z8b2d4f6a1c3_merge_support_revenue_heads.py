"""Establish the revenue baseline before downstream support and artifact migrations.

The support integrity chain already descends from the later artifact/security
line. Making this revision depend on that support head creates a cycle because
the artifact evidence revision below depends on this revision. Keep the single
revenue parent; the support chain is applied later through its existing ancestry.
"""
from typing import Sequence, Union

revision: str = "z8b2d4f6a1c3"
down_revision: Union[str, Sequence[str], None] = "z7a1c9e3f5b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: migration history is linearized; use a reviewed "
        "forward migration rather than reopening divergent schema heads."
    )
