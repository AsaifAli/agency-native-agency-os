from alembic import op

"""Converge evaluation attestation and artifact inspection migration heads.

Revision ID: td20261205e5
Revises: e6a2c4f8b0d2, td20261205d4
"""

revision = "td20261205e5"
down_revision = ("e6a2c4f8b0d2", "td20261205d4")
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(
        "GRANT UPDATE (created_at) ON TABLE public.agents "
        "TO agency_os_worker"
    )


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: this merge preserves independent schema histories."
    )
