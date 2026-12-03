"""Converge equivalent forward-only migration merges created concurrently.

Both parent revisions merge the same two original heads. This final no-op
merge preserves both revisions and restores one Alembic head.
"""
revision = "e5a7c9d1f3b5"
down_revision = ("d4f6a8b0c2e4", "d4f6a8c0e2b4")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: concurrent merge revisions are retained "
        "in the migration history."
    )
