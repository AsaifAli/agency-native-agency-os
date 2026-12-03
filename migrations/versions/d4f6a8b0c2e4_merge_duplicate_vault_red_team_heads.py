"""Merge duplicate forward-only Vault/Red Team migration heads.

The two parent revisions represent identical merge points created concurrently.
This empty merge preserves both histories and restores one Alembic head.
"""
revision = "f4a8c0e2b6d4"
down_revision = ("c3d5e7f9a1b2", "c3e7a9b1d5f2")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: duplicate merge history is preserved "
        "by this forward-only Alembic merge."
    )
