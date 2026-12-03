"""Restore a previously published no-op merge revision for DB compatibility.

This revision was removed during duplicate-merge cleanup. It is restored so
persistent databases stamped at this revision remain traversable by Alembic.
"""
revision = "f4a8c0e2b6d4"
down_revision = ("c3d5e7f9a1b2", "c3e7a9b1d5f2")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: this legacy merge revision is retained "
        "for deployed database migration-history compatibility."
    )
