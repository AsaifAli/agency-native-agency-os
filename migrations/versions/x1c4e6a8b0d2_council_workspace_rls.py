"""Tighten Council FORCE-RLS from organization to workspace grants.

The original Council table migration established tenant isolation. This additive
policy cutover applies the exact workspace grant predicate used by the rest of
the human authorization model while preserving machine workspace scoping.
"""
from alembic import op

revision = "x1c4e6a8b0d2"
down_revision = "w4f6a8b0c1d3"
branch_labels = None
depends_on = None

_TABLES = ("council_sessions", "council_participants")


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    predicate = """(
        agency_os_private.user_has_workspace_access(
            org_id, workspace_id,
            nullif(current_setting('agency_os.user_id', true), '')
        )
        OR (
            org_id = nullif(current_setting('agency_os.machine_org_id', true), '')
            AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), '')
        )
    )"""
    for table in _TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON public.{table}")
        op.execute(
            f"CREATE POLICY tenant_isolation ON public.{table} "
            f"USING {predicate} WITH CHECK {predicate}"
        )


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: reverting Council RLS to organization-wide "
        "access would weaken workspace isolation."
    )
