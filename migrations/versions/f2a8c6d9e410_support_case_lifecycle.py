"""Add workspace-scoped support cases and communication records.

Revision ID: f2a8c6d9e410
Revises: q1a2b3c4d5e6
"""
from alembic import op
import sqlalchemy as sa

revision = "f2a8c6d9e410"
down_revision = "q1a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("contract_records") as batch_op:
        batch_op.create_unique_constraint("uq_contract_records_scope_id", ["org_id", "workspace_id", "id"])
    op.create_table(
        "support_cases",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("client_id", sa.String(36), nullable=False),
        sa.Column("contract_id", sa.String(36), nullable=False),
        sa.Column("project_id", sa.String(36), nullable=True),
        sa.Column("task_id", sa.String(36), nullable=True),
        sa.Column("title", sa.String(240), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("priority", sa.String(16), nullable=False, server_default="normal"),
        sa.Column("status", sa.String(24), nullable=False, server_default="open"),
        sa.Column("assigned_to_user_id", sa.String(36), nullable=True),
        sa.Column("response_sla_hours", sa.Integer(), nullable=True),
        sa.Column("response_due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("first_response_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_note", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_by", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("org_id", "workspace_id", "id", name="uq_support_cases_scope_id"),
        sa.CheckConstraint("status IN ('open','in_progress','waiting_on_client','resolved','closed')", name="ck_support_case_status"),
        sa.CheckConstraint("priority IN ('low','normal','high','urgent')", name="ck_support_case_priority"),
        sa.CheckConstraint("response_sla_hours IS NULL OR response_sla_hours BETWEEN 1 AND 720", name="ck_support_case_sla_hours"),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "client_id"],
            ["clients.org_id", "clients.workspace_id", "clients.id"],
            ondelete="RESTRICT", name="fk_support_cases_client_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "contract_id"],
            ["contract_records.org_id", "contract_records.workspace_id", "contract_records.id"],
            ondelete="RESTRICT", name="fk_support_cases_contract_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "project_id"],
            ["projects.org_id", "projects.workspace_id", "projects.id"],
            ondelete="RESTRICT", name="fk_support_cases_project_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "task_id"],
            ["tasks.org_id", "tasks.workspace_id", "tasks.id"],
            ondelete="RESTRICT", name="fk_support_cases_task_scope"),
        sa.ForeignKeyConstraint(["assigned_to_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="RESTRICT"),
    )
    op.create_index("ix_support_cases_org_id", "support_cases", ["org_id"])
    op.create_index("ix_support_cases_workspace_id", "support_cases", ["workspace_id"])
    op.create_index("ix_support_cases_client_id", "support_cases", ["client_id"])
    op.create_index("ix_support_cases_contract_id", "support_cases", ["contract_id"])
    op.create_index("ix_support_cases_project_id", "support_cases", ["project_id"])
    op.create_index("ix_support_cases_task_id", "support_cases", ["task_id"])
    op.create_index("ix_support_cases_scope_status_priority", "support_cases", ["org_id", "workspace_id", "status", "priority"])
    op.create_index("ix_support_cases_scope_response_due", "support_cases", ["org_id", "workspace_id", "response_due_at"])

    op.create_table(
        "support_case_messages",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("case_id", sa.String(36), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("delivery_status", sa.String(16), nullable=False, server_default="recorded"),
        sa.Column("external_reference", sa.String(240), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('internal_note','client_inbound','outbound_draft','outbound_sent')", name="ck_support_case_message_kind"),
        sa.CheckConstraint("delivery_status IN ('recorded','draft')", name="ck_support_case_message_delivery_status"),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "case_id"],
            ["support_cases.org_id", "support_cases.workspace_id", "support_cases.id"],
            ondelete="CASCADE", name="fk_support_case_messages_case_scope"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="RESTRICT"),
    )
    op.create_index("ix_support_case_messages_org_id", "support_case_messages", ["org_id"])
    op.create_index("ix_support_case_messages_workspace_id", "support_case_messages", ["workspace_id"])
    op.create_index("ix_support_case_messages_case_id", "support_case_messages", ["case_id"])
    op.create_index("ix_support_case_messages_scope_case_created", "support_case_messages", ["org_id", "workspace_id", "case_id", "created_at"])

    if op.get_bind().dialect.name != "postgresql":
        return

    for table in ("support_cases", "support_case_messages"):
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        predicate = """(
            agency_os_private.user_has_workspace_access(
                org_id, workspace_id,
                nullif(current_setting('agency_os.user_id', true), '')
            )
        )"""
        op.execute(
            f"CREATE POLICY tenant_isolation ON public.{table} "
            f"USING {predicate} WITH CHECK {predicate}"
        )
        op.execute(f"REVOKE ALL ON TABLE public.{table} FROM agency_os_worker")

    op.execute("GRANT SELECT, INSERT ON TABLE public.support_cases TO agency_os_app")
    op.execute("REVOKE UPDATE, DELETE ON TABLE public.support_cases FROM agency_os_app")
    op.execute("""
        GRANT UPDATE (
            status, assigned_to_user_id, first_response_at, resolved_at, closed_at,
            resolution_note, updated_at
        ) ON TABLE public.support_cases TO agency_os_app
    """)
    op.execute("GRANT SELECT, INSERT ON TABLE public.support_case_messages TO agency_os_app")
    op.execute("REVOKE UPDATE, DELETE ON TABLE public.support_case_messages FROM agency_os_app")

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.enforce_support_case_transition()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, public
        AS $function$
        BEGIN
            IF NEW.status = OLD.status THEN
                RETURN NEW;
            END IF;
            IF NOT (
                (OLD.status = 'open' AND NEW.status IN ('in_progress','waiting_on_client')) OR
                (OLD.status = 'in_progress' AND NEW.status IN ('waiting_on_client','resolved')) OR
                (OLD.status = 'waiting_on_client' AND NEW.status IN ('in_progress','resolved')) OR
                (OLD.status = 'resolved' AND NEW.status IN ('in_progress','closed'))
            ) THEN
                RAISE EXCEPTION 'invalid support case transition'
                    USING ERRCODE = '23514';
            END IF;
            IF NEW.status = 'resolved' AND length(trim(NEW.resolution_note)) < 10 THEN
                RAISE EXCEPTION 'support case resolution evidence is required'
                    USING ERRCODE = '23514';
            END IF;
            IF NEW.status = 'closed' AND OLD.status <> 'resolved' THEN
                RAISE EXCEPTION 'only resolved support cases can be closed'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.enforce_support_case_transition()
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION agency_os_private.enforce_support_case_transition()
        FROM PUBLIC
    """)
    op.execute("""
        GRANT EXECUTE ON FUNCTION agency_os_private.enforce_support_case_transition()
        TO agency_os_app
    """)
    op.execute("""
        CREATE TRIGGER support_case_transition_guard
        BEFORE UPDATE OF status ON public.support_cases
        FOR EACH ROW EXECUTE FUNCTION agency_os_private.enforce_support_case_transition()
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS support_case_transition_guard ON public.support_cases")
        op.execute("DROP FUNCTION IF EXISTS agency_os_private.enforce_support_case_transition()")
        for table in ("support_cases", "support_case_messages"):
            op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON public.{table}")
            op.execute(f"ALTER TABLE public.{table} NO FORCE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE public.{table} DISABLE ROW LEVEL SECURITY")
    op.drop_table("support_case_messages")
    op.drop_table("support_cases")
    with op.batch_alter_table("contract_records") as batch_op:
        batch_op.drop_constraint("uq_contract_records_scope_id", type_="unique")
