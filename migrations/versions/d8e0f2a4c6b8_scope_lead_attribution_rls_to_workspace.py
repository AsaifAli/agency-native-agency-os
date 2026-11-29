"""Scope lead attribution RLS to the exact authorized workspace."""
from alembic import op


revision = "d8e0f2a4c6b8"
down_revision = "c7d9e1f3a5b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute(
        "DROP POLICY IF EXISTS tenant_isolation "
        "ON public.lead_attribution_touchpoints"
    )
    op.execute("""
        CREATE POLICY tenant_isolation
        ON public.lead_attribution_touchpoints
        USING (
            agency_os_private.user_has_workspace_access(
                org_id,
                workspace_id,
                nullif(current_setting('agency_os.user_id', true), '')
            )
        )
        WITH CHECK (
            agency_os_private.user_has_workspace_access(
                org_id,
                workspace_id,
                nullif(current_setting('agency_os.user_id', true), '')
            )
        )
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: restoring org-wide attribution visibility "
        "would weaken workspace isolation."
    )
