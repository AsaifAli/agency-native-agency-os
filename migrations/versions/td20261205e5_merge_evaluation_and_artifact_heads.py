"""Converge evaluation attestation and artifact inspection migration heads.

Revision ID: td20261205e5
Revises: e6a2c4f8b0d2, td20261205d4
"""

revision = "td20261205e5"
down_revision = ("e6a2c4f8b0d2", "td20261205d4")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: this merge preserves independent schema histories."
    )
