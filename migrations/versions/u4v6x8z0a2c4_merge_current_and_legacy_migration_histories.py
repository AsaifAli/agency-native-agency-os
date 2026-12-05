"""Merge current schema work with restored legacy Alembic history nodes."""
revision = "u4v6x8z0a2c4"
down_revision = (
    "t3v5x7z9b1d3",
    "f5b9d1e3a7c2",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: this merge preserves current schema and "
        "legacy migration-history compatibility."
    )
