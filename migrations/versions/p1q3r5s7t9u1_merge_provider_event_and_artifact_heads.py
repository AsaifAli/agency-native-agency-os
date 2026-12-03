"""Converge provider-event deduplication and artifact worker schema histories.

Revision ID: p1q3r5s7t9u1
Revises: a1b3c5d7e9f1, n9b1d3f5a7c9
"""
revision = "p1q3r5s7t9u1"
down_revision = ("a1b3c5d7e9f1", "n9b1d3f5a7c9")
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Schema-neutral merge: both parent revisions must be applied before head.
    pass


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: provider event deduplication and artifact "
        "worker schema histories must remain converged."
    )
