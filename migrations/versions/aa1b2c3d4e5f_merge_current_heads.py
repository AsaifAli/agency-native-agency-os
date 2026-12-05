"""Merge the current worker/security and application migration heads.

The application lineage already descends from the worker/security lineage
through z6f1b3d8a2c5. Declaring that ancestor alongside its descendant creates
redundant merge ancestry and prevents Alembic from traversing the graph.
This no-op revision preserves the complete schema history with one parent.
"""

revision: str = "aa1b2c3d4e5f"
down_revision = "m4c8e2a6f913"
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
