"""Merge Council workspace RLS and deletion governance migration heads."""
from alembic import op

revision = "td20261206c3"
down_revision = ("td20261206b2", "x1c4e6a8b0d2")
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Both parents contain independent additive schema work.
    pass


def downgrade() -> None:
    raise RuntimeError("Unsafe downgrade refused: merged governance schema is audit-relevant.")
