"""Harden artifact machine RLS and explicitly deny worker table access.

Revision ID: f4c0e2a6b8d1
Revises: f3b9d1e7a205

The original artifact policy already checks exact human workspace grants.
This additive revision prevents the dedicated worker login from satisfying
the machine-GUC branch and explicitly removes artifact table privileges.
"""
from alembic import op

revision = "f4c0e2a6b8d1"
down_revision = "f3b9d1e7a205"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("ALTER TABLE public.artifacts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.artifacts FORCE ROW LEVEL SECURITY")
    op.execute("DROP POLICY IF EXISTS artifact_tenant_isolation ON public.artifacts")

    human = (
        "(agency_os_private.user_has_org_access("
        "org_id, nullif(current_setting('agency_os.user_id', true), '')) "
        "AND agency_os_private.user_has_workspace_access("
        "org_id, workspace_id, nullif(current_setting('agency_os.user_id', true), '')))"
    )
    machine = (
        "(session_user <> 'agency_os_worker' "
        "AND org_id = nullif(current_setting('agency_os.machine_org_id', true), '') "
        "AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), ''))"
    )
    predicate = f"({human} OR {machine})"
    op.execute(
        "CREATE POLICY artifact_tenant_isolation ON public.artifacts "
        f"USING ({predicate}) WITH CHECK ({predicate})"
    )
    op.execute(
        "REVOKE ALL ON TABLE public.artifacts FROM PUBLIC, agency_os_worker"
    )


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: restoring an artifact machine policy that "
        "does not exclude agency_os_worker would weaken the database boundary"
    )
