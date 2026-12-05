"""Replace organization-only human RLS with explicit workspace grants.

The original requirement-traceability migration is immutable. This forward
migration tightens its five policies while preserving the exact-workspace
machine identity path. Downgrade is intentionally refused because restoring
organization-wide access would reopen a cross-workspace disclosure.
"""
from alembic import op


revision = "q5c3d7e9a1b4"
down_revision = "q4b2c3d4e5f6"
branch_labels = None
depends_on = None


REQUIREMENT_TABLES = (
    "project_requirements",
    "project_requirement_revisions",
    "requirement_task_links",
    "requirement_qa_issue_links",
    "requirement_evaluation_links",
)


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    human_predicate = (
        "agency_os_private.user_has_workspace_access("
        "org_id, workspace_id, "
        "nullif(current_setting('agency_os.user_id', true), ''))"
    )
    machine_predicate = (
        "(org_id = nullif(current_setting('agency_os.machine_org_id', true), '') "
        "AND workspace_id = nullif("
        "current_setting('agency_os.machine_workspace_id', true), ''))"
    )
    predicate = f"({human_predicate} OR {machine_predicate})"

    for table in REQUIREMENT_TABLES:
        op.execute(
            f'DROP POLICY IF EXISTS tenant_isolation ON public."{table}"'
        )
        op.execute(
            f'CREATE POLICY tenant_isolation ON public."{table}" '
            f'USING ({predicate}) WITH CHECK ({predicate})'
        )


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: restoring organization-level human access "
        "would reopen cross-workspace access to requirement traceability data."
    )
