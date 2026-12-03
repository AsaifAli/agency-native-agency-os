"""Join the independent worker-maintenance and application migration heads."""
from alembic import op


revision = "ab2d4f6a8c0e"
down_revision = (
    "aa1c3e5f7b9d",
    "b3e5f7a9c1d2",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
