"""Merge the QA issue and Red Team release-governance migration heads.

This is a schema-neutral merge. Both branches contain already-reviewed forward
migrations and must remain in history; do not rewrite either parent revision.
"""

revision = "b7d9f1a3c5e8"
down_revision = ("a0b2c4d6e8f1", "f4a6c8d0e2b3")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: this merge joins QA ownership and append-only "
        "Red Team release-governance history."
    )
