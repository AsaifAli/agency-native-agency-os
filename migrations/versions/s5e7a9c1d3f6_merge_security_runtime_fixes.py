"""Merge forward security fixes for machine sessions and worker runtime grants.

This no-op revision joins two independent, additive repairs based on the
Red Team schema head. It preserves both histories without collapsing either
security boundary.
"""
revision = "s5e7a9c1d3f6"
down_revision = ("s1a2b3c4d5e6", "s4e6f8a0b2c4")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: security runtime grants and exact session "
        "scope must be corrected with reviewed forward migrations."
    )
