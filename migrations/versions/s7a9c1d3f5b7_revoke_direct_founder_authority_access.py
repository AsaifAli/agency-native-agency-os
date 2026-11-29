"""Keep founder authority records accessible only through audited definer APIs.

Application authorization must call the narrowly scoped SECURITY DEFINER
functions; direct table access would permit bypassing the founder authority
boundary even with row-level security enabled.
"""
from alembic import op

revision = "s7a9c1d3f5b7"
down_revision = "s6f8a0b2c4d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute(
        "REVOKE ALL PRIVILEGES ON TABLE public.founder_authorities "
        "FROM PUBLIC, agency_os_app, agency_os_worker"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: direct founder-authority table access "
        "would bypass the audited authorization functions."
    )
