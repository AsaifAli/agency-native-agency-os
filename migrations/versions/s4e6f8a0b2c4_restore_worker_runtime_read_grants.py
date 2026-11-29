"""Restore the exact worker read/write grants required by runtime paths.

The least-privilege cutover revoked legacy grants. These are the narrow
capabilities still required by the execution processor, alert inspection, and
provider-usage ledger. Existing RLS policies continue to enforce workspace and
execution scope.
"""
from alembic import op

revision = "s4e6f8a0b2c4"
down_revision = "r3d7e9a1c5f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute(
        "GRANT SELECT ON TABLE public.agent_versions "
        "TO agency_os_worker"
    )
    op.execute(
        "GRANT SELECT ON TABLE public.operational_alerts "
        "TO agency_os_worker"
    )
    op.execute(
        "GRANT SELECT, INSERT ON TABLE public.provider_usage_observations "
        "TO agency_os_worker"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute(
        "REVOKE SELECT ON TABLE public.agent_versions "
        "FROM agency_os_worker"
    )
    op.execute(
        "REVOKE SELECT ON TABLE public.operational_alerts "
        "FROM agency_os_worker"
    )
    op.execute(
        "REVOKE SELECT, INSERT ON TABLE public.provider_usage_observations "
        "FROM agency_os_worker"
    )
