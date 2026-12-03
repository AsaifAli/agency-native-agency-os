"""Converge checkpoint identity and Red Team runner digest migration heads.

This schema-neutral merge preserves both independently reviewed migration
histories and restores the single Alembic head invariant.
"""

revision = "m8n0p2r4t6v8"
down_revision = ("f2a4c6e8b0d1", "r5c6d7e8f9a0")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: checkpoint identity and Red Team "
        "attestation migration histories must remain converged."
    )
