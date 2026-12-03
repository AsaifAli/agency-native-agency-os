"""Unify the parallel schema-neutral QA/release-governance merge revisions.

Both merge revisions were committed on main from the same two reviewed parents.
This final merge preserves both revision histories without rewriting either.
"""

revision = "c4e6a8b0d2f4"
down_revision = ("b7d9f1a3c5e8", "b5d7f9a1c3e5")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: this merge preserves parallel QA and "
        "Red Team release-governance migration histories."
    )
