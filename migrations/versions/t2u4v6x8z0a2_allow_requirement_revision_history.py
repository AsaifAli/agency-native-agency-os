"""Allow multiple append-only revisions per project requirement."""

from alembic import op
import sqlalchemy as sa


revision = "t2u4v6x8z0a2"
down_revision = "s9t1v3x5z7b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("project_requirement_revisions") as batch_op:
        batch_op.drop_constraint(
            "uq_project_requirement_revision_scope_id",
            type_="unique",
        )


def downgrade() -> None:
    bind = op.get_bind()
    duplicate = bind.execute(sa.text("""
        SELECT 1
        FROM project_requirement_revisions
        GROUP BY org_id, workspace_id, project_id, requirement_id
        HAVING count(*) > 1
        LIMIT 1
    """)).first()

    if duplicate:
        raise RuntimeError(
            "Cannot restore one-revision-per-requirement constraint: "
            "multiple revisions already exist. Preserve revision history."
        )

    with op.batch_alter_table("project_requirement_revisions") as batch_op:
        batch_op.create_unique_constraint(
            "uq_project_requirement_revision_scope_id",
            ["org_id", "workspace_id", "project_id", "requirement_id"],
        )
