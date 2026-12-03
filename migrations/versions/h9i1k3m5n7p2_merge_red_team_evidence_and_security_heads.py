"""Join the existing schema merge with the Red Team evidence lifecycle chain.

This merge preserves the independent worker privilege/runtime branch and the
QA/Red Team governance branch without rewriting either migration history.
"""
revision = "h9i1k3m5n7p2"
down_revision = ("c4e6a8b0d2f4", "g8h0j2l4n6p8")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: this merge preserves independent security "
        "and Red Team evidence migration histories."
    )
