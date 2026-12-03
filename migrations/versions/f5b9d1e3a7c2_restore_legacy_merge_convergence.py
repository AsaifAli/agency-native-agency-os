"""Restore a previously published no-op merge convergence revision.

The revision is retained as a compatibility node for databases that may have
recorded it in alembic_version before the duplicate-merge cleanup.
"""
revision = "f5b9d1e3a7c2"
# e5a7c9d1f3b5 is already an ancestor of these active merge heads.
# Listing it separately causes Alembic to delete a version row twice.
down_revision = (
    "f4a8c0e2b6d4",
    "d4f6a8c0e2b4",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: this legacy merge convergence revision "
        "is retained for deployed database migration-history compatibility."
    )
