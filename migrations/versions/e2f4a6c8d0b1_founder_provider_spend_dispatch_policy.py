"""Add founder-controlled Claude dispatch stop and versioned spend policy.

The API role may mutate policy rows only through founder-authorized RLS
policies. Workers remain read-only for policy state and retain their existing
accounting-table privileges.
"""
from alembic import op
import sqlalchemy as sa


revision = "e2f4a6c8d0b1"
down_revision = "f1a3c5e7b9d1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "provider_spend_policies",
        sa.Column("dispatch_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    op.add_column(
        "provider_spend_policies",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_check_constraint(
        "ck_provider_spend_policy_version_positive",
        "provider_spend_policies",
        "version >= 1",
    )

    if op.get_bind().dialect.name != "postgresql":
        return

    # Policy reads remain available to workspace users, machine-scoped reads,
    # and workers. Writes are separated and require explicit founder authority.
    tenant_predicate = """
        (
            agency_os_private.user_has_workspace_access(
                org_id, workspace_id,
                nullif(current_setting('agency_os.user_id', true), '')
            )
            OR (
                session_user <> 'agency_os_worker'
                AND org_id = nullif(current_setting('agency_os.machine_org_id', true), '')
                AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), '')
            )
            OR (
                session_user = 'agency_os_worker'
                AND (
                    agency_os_private.worker_has_execution_context(org_id, workspace_id, NULL)
                    OR agency_os_private.worker_has_workspace_context(org_id, workspace_id)
                )
            )
        )
    """
    founder_predicate = """
        agency_os_private.user_has_founder_authority(
            org_id, nullif(current_setting('agency_os.user_id', true), '')
        )
    """

    op.execute("DROP POLICY IF EXISTS tenant_isolation ON public.provider_spend_policies")
    op.execute(
        "CREATE POLICY tenant_isolation ON public.provider_spend_policies "
        f"FOR SELECT USING ({tenant_predicate})"
    )
    op.execute(
        "CREATE POLICY founder_policy_insert ON public.provider_spend_policies "
        f"FOR INSERT WITH CHECK ({founder_predicate})"
    )
    op.execute(
        "CREATE POLICY founder_policy_update ON public.provider_spend_policies "
        f"FOR UPDATE USING ({founder_predicate}) WITH CHECK ({founder_predicate})"
    )

    op.execute(
        "REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON TABLE public.provider_spend_policies "
        "FROM PUBLIC, agency_os_app, agency_os_worker"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON TABLE public.provider_spend_policies TO agency_os_app"
    )
    op.execute(
        "GRANT SELECT ON TABLE public.provider_spend_policies TO agency_os_worker"
    )


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: removing the dispatch stop or restoring "
        "workspace-member policy writes could re-enable unauthorized Claude spend."
    )
