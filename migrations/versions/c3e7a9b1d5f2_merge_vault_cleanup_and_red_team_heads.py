"""Merge Vault cleanup lifecycle with the existing Red Team worker scope head.

No schema operations are performed here. Both parent migrations remain intact;
this forward-only merge restores the repository's single-head Alembic invariant.
"""
revision = "c3e7a9b1d5f2"
down_revision = ("b2e6f8a0c4d1", "n7p9r1t3v5x7")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: this merge preserves the Vault cleanup and "
        "Red Team worker-scope migration histories."
    )
