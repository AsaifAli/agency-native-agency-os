"""Join the independent telephony, worker-maintenance, and Red Team migration heads."""
from alembic import op


revision = "ab2d4f6a8c0e"
down_revision = (
    "aa2b3c4d5e6f",
    "aa1c3e5f7b9d",
    "b3e5f7a9c1d2",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
