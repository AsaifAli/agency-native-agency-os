"""Allow the worker to lock an authorized agent row without broad DML grants.

The execution processor revalidates the live agent state under SELECT FOR UPDATE
before provider I/O. PostgreSQL requires UPDATE privilege for that row lock.
Grant only the immutable-at-runtime created_at column; tenant visibility and
execution scope remain enforced by the existing FORCE RLS policies.
"""
from alembic import op

revision = "te20261205c3"
down_revision = "td20261205b2"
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
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute(
        "REVOKE UPDATE (created_at) ON TABLE public.agents "
        "FROM agency_os_worker"
    )
