"""Merge worker claim and provider-usage security migration heads.

Both migrations are required: one reconciles worker claim attempt numbering
and return types; the other narrows provider usage ledger access to the
execution/attempt lease boundary. This revision joins their histories without
changing either migration's schema or policy operations.
"""
from alembic import op


revision = "c8d2e4f6a0b1"
down_revision = ("e4b6c8d0f2a4", "f1a3c5e7b9d2")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
