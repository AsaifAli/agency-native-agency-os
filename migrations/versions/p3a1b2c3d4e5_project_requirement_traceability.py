"""Add workspace-isolated project requirement traceability.

Requirement revisions are append-only. All relationship edges are protected by
composite tenant/project/task foreign keys and all new tables use FORCE RLS.
"""
from alembic import op
import sqlalchemy as sa


revision = "p3a1b2c3d4e5"
down_revision = "f6a8c0e2b4d6"
branch_labels = None
depends_on = None


TENANT_TABLES = (
    "project_requirements",
    "project_requirement_revisions",
    "requirement_task_links",
    "requirement_qa_issue_links",
    "requirement_evaluation_links",
)


def upgrade() -> None:
    bind = op.get_bind()

    # Composite keys make project/task/evaluation relationships enforceable by
    # PostgreSQL itself rather than trusting route-level filtering.
    op.create_unique_constraint(
        "uq_projects_scope_id_requirement", "projects",
        ["org_id", "workspace_id", "id"],
    )
    op.create_unique_constraint(
        "uq_milestones_scope_project_id", "milestones",
        ["org_id", "workspace_id", "project_id", "id"],
    )
    op.create_unique_constraint(
        "uq_tasks_scope_milestone_id", "tasks",
        ["org_id", "workspace_id", "milestone_id", "id"],
    )
    op.create_unique_constraint(
        "uq_qa_issues_scope_project_id", "qa_issues",
        ["org_id", "workspace_id", "project_id", "id"],
    )
    op.create_unique_constraint(
        "uq_evaluation_runs_scope_task", "evaluation_runs",
        ["org_id", "workspace_id", "id", "task_id"],
    )

    op.create_table(
        "project_requirements",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("project_id", sa.String(36), nullable=False),
        sa.Column("requirement_key", sa.String(80), nullable=False),
        sa.Column("current_revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("status", sa.String(24), server_default="draft", nullable=False),
        sa.Column("created_by_user_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "project_id", "id",
            name="uq_project_requirements_scope_project_id",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "project_id", "requirement_key",
            name="uq_project_requirements_project_key",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id"],
            ["projects.org_id", "projects.workspace_id", "projects.id"],
            ondelete="CASCADE", name="fk_project_requirements_project_scope",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"], ["users.id"],
            ondelete="RESTRICT", name="fk_project_requirements_created_by",
        ),
        sa.CheckConstraint(
            "status IN ('draft','approved','implemented','verified','waived')",
            name="ck_project_requirement_status",
        ),
        sa.CheckConstraint(
            "current_revision >= 1", name="ck_project_requirement_revision_positive",
        ),
        sa.CheckConstraint(
            "length(trim(requirement_key)) > 0",
            name="ck_project_requirement_key_nonempty",
        ),
    )
    op.create_index(
        "ix_project_requirements_scope_status", "project_requirements",
        ["org_id", "workspace_id", "project_id", "status"],
    )

    op.create_table(
        "project_requirement_revisions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("project_id", sa.String(36), nullable=False),
        sa.Column("requirement_id", sa.String(36), nullable=False),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(240), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("priority", sa.String(16), server_default="normal", nullable=False),
        sa.Column("category", sa.String(80), server_default="functional", nullable=False),
        sa.Column("acceptance_criteria", sa.JSON(), nullable=False),
        sa.Column("change_reason", sa.Text(), nullable=False),
        sa.Column("created_by_user_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "requirement_id", "revision_number",
            name="uq_project_requirement_revision_number",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "project_id", "requirement_id",
            name="uq_project_requirement_revision_scope_id",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id", "requirement_id"],
            [
                "project_requirements.org_id", "project_requirements.workspace_id",
                "project_requirements.project_id", "project_requirements.id",
            ],
            ondelete="RESTRICT", name="fk_project_requirement_revision_requirement_scope",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"], ["users.id"],
            ondelete="RESTRICT", name="fk_project_requirement_revisions_created_by",
        ),
        sa.CheckConstraint(
            "revision_number >= 1", name="ck_project_requirement_revision_positive",
        ),
        sa.CheckConstraint(
            "priority IN ('low','normal','high','critical')",
            name="ck_project_requirement_revision_priority",
        ),
    )
    op.create_index(
        "ix_project_requirement_revisions_history",
        "project_requirement_revisions",
        ["org_id", "workspace_id", "requirement_id", "revision_number"],
    )

    op.create_table(
        "requirement_task_links",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("project_id", sa.String(36), nullable=False),
        sa.Column("requirement_id", sa.String(36), nullable=False),
        sa.Column("milestone_id", sa.String(36), nullable=False),
        sa.Column("task_id", sa.String(36), nullable=False),
        sa.Column("created_by_user_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "requirement_id", "task_id",
            name="uq_requirement_task_link_pair",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id", "requirement_id"],
            [
                "project_requirements.org_id", "project_requirements.workspace_id",
                "project_requirements.project_id", "project_requirements.id",
            ],
            ondelete="CASCADE", name="fk_requirement_task_link_requirement_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id", "milestone_id"],
            ["milestones.org_id", "milestones.workspace_id", "milestones.project_id", "milestones.id"],
            ondelete="RESTRICT", name="fk_requirement_task_link_milestone_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "milestone_id", "task_id"],
            ["tasks.org_id", "tasks.workspace_id", "tasks.milestone_id", "tasks.id"],
            ondelete="RESTRICT", name="fk_requirement_task_link_task_milestone_scope",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"], ["users.id"],
            ondelete="RESTRICT", name="fk_requirement_task_links_created_by",
        ),
    )
    op.create_index(
        "ix_requirement_task_links_scope_task", "requirement_task_links",
        ["org_id", "workspace_id", "task_id"],
    )

    op.create_table(
        "requirement_qa_issue_links",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("project_id", sa.String(36), nullable=False),
        sa.Column("requirement_id", sa.String(36), nullable=False),
        sa.Column("qa_issue_id", sa.String(36), nullable=False),
        sa.Column("created_by_user_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "requirement_id", "qa_issue_id",
            name="uq_requirement_qa_issue_link_pair",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id", "requirement_id"],
            [
                "project_requirements.org_id", "project_requirements.workspace_id",
                "project_requirements.project_id", "project_requirements.id",
            ],
            ondelete="CASCADE", name="fk_requirement_qa_link_requirement_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id", "qa_issue_id"],
            ["qa_issues.org_id", "qa_issues.workspace_id", "qa_issues.project_id", "qa_issues.id"],
            ondelete="RESTRICT", name="fk_requirement_qa_link_issue_scope",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"], ["users.id"],
            ondelete="RESTRICT", name="fk_requirement_qa_issue_links_created_by",
        ),
    )
    op.create_index(
        "ix_requirement_qa_issue_links_scope_issue", "requirement_qa_issue_links",
        ["org_id", "workspace_id", "qa_issue_id"],
    )

    op.create_table(
        "requirement_evaluation_links",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("project_id", sa.String(36), nullable=False),
        sa.Column("requirement_id", sa.String(36), nullable=False),
        sa.Column("task_id", sa.String(36), nullable=False),
        sa.Column("evaluation_run_id", sa.String(36), nullable=False),
        sa.Column("created_by_user_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "requirement_id", "evaluation_run_id",
            name="uq_requirement_evaluation_link_pair",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "project_id", "requirement_id"],
            [
                "project_requirements.org_id", "project_requirements.workspace_id",
                "project_requirements.project_id", "project_requirements.id",
            ],
            ondelete="CASCADE", name="fk_requirement_eval_link_requirement_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "requirement_id", "task_id"],
            [
                "requirement_task_links.org_id", "requirement_task_links.workspace_id",
                "requirement_task_links.requirement_id", "requirement_task_links.task_id",
            ],
            ondelete="RESTRICT", name="fk_requirement_eval_link_task_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "evaluation_run_id", "task_id"],
            ["evaluation_runs.org_id", "evaluation_runs.workspace_id", "evaluation_runs.id", "evaluation_runs.task_id"],
            ondelete="RESTRICT", name="fk_requirement_eval_link_evaluation_task_scope",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"], ["users.id"],
            ondelete="RESTRICT", name="fk_requirement_eval_links_created_by",
        ),
    )
    op.create_index(
        "ix_requirement_evaluation_links_scope_eval", "requirement_evaluation_links",
        ["org_id", "workspace_id", "evaluation_run_id"],
    )

    if bind.dialect.name == "postgresql":
        op.execute("""
            CREATE OR REPLACE FUNCTION agency_os_private.reject_requirement_revision_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            SET search_path = pg_catalog, public, agency_os_private
            AS $function$
            BEGIN
                RAISE EXCEPTION 'project requirement revisions are append-only'
                    USING ERRCODE = '55000';
            END
            $function$
        """)
        op.execute("""
            CREATE TRIGGER trg_requirement_revisions_append_only
            BEFORE UPDATE OR DELETE ON public.project_requirement_revisions
            FOR EACH ROW EXECUTE FUNCTION
                agency_os_private.reject_requirement_revision_mutation()
        """)
        op.execute(
            "ALTER FUNCTION agency_os_private.reject_requirement_revision_mutation() "
            "OWNER TO agency_os_migrator"
        )

        for table in TENANT_TABLES:
            op.execute(f'ALTER TABLE public."{table}" ENABLE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE public."{table}" FORCE ROW LEVEL SECURITY')
            predicate = (
                "agency_os_private.user_has_org_access("
                "org_id, nullif(current_setting('agency_os.user_id', true), '')) "
                "OR (org_id = nullif(current_setting('agency_os.machine_org_id', true), '') "
                "AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), ''))"
            )
            op.execute(
                f'CREATE POLICY tenant_isolation ON public."{table}" '
                f'USING ({predicate}) WITH CHECK ({predicate})'
            )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        count = bind.execute(
            sa.text("SELECT count(*) FROM public.project_requirement_revisions")
        ).scalar_one()
        if count:
            raise RuntimeError(
                "Unsafe downgrade refused: requirement revision history exists; "
                "preserve the append-only delivery audit trail."
            )
        op.execute(
            "DROP TRIGGER IF EXISTS trg_requirement_revisions_append_only "
            "ON public.project_requirement_revisions"
        )
        op.execute(
            "DROP FUNCTION IF EXISTS "
            "agency_os_private.reject_requirement_revision_mutation()"
        )
        for table in reversed(TENANT_TABLES):
            op.execute(f'DROP POLICY IF EXISTS tenant_isolation ON public."{table}"')
            op.execute(f'ALTER TABLE public."{table}" NO FORCE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE public."{table}" DISABLE ROW LEVEL SECURITY')

    op.drop_index("ix_requirement_evaluation_links_scope_eval", table_name="requirement_evaluation_links")
    op.drop_table("requirement_evaluation_links")
    op.drop_index("ix_requirement_qa_issue_links_scope_issue", table_name="requirement_qa_issue_links")
    op.drop_table("requirement_qa_issue_links")
    op.drop_index("ix_requirement_task_links_scope_task", table_name="requirement_task_links")
    op.drop_table("requirement_task_links")
    op.drop_index("ix_project_requirement_revisions_history", table_name="project_requirement_revisions")
    op.drop_table("project_requirement_revisions")
    op.drop_index("ix_project_requirements_scope_status", table_name="project_requirements")
    op.drop_table("project_requirements")

    op.drop_constraint("uq_evaluation_runs_scope_task", "evaluation_runs", type_="unique")
    op.drop_constraint("uq_qa_issues_scope_project_id", "qa_issues", type_="unique")
    op.drop_constraint("uq_tasks_scope_milestone_id", "tasks", type_="unique")
    op.drop_constraint("uq_milestones_scope_project_id", "milestones", type_="unique")
    op.drop_constraint("uq_projects_scope_id_requirement", "projects", type_="unique")
