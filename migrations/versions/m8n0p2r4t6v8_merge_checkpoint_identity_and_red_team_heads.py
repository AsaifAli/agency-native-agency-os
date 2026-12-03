"""Release boundary after the checkpoint identity and Red Team digest merge.

The parent revision already merges the independent checkpoint and Red Team
histories. This schema-neutral successor preserves the published revision ID
without redundantly declaring an ancestor as a second parent.
"""

revision = "m8n0p2r4t6v8"
down_revision = "r5c6d7e8f9a0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: checkpoint identity and Red Team "
        "attestation migration histories must remain converged."
    )
