"""Remove inherited mutation grants from append-only Red Team lifecycle tables."""
from alembic import op


revision = "f1a3c5e7b9d1"
down_revision = "e9b1d3f5a7c2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # The initial tenant-RLS migration grants broad privileges to agency_os_app
    # by default. The lifecycle migration's SELECT/INSERT grant does not remove
    # those inherited direct grants, so explicitly revoke all mutation rights.
    op.execute("""
        REVOKE UPDATE, DELETE, TRUNCATE
        ON TABLE public.red_team_finding_remediations,
                 public.red_team_finding_verifications
        FROM agency_os_app
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: restoring mutation privileges would violate "
        "the append-only Red Team finding lifecycle."
    )
