"""Add auditable manual support-case escalation tracking.

Revision ID: f3b9d1e7a205
Revises: f2a8c6d9e410
"""
from alembic import op
import sqlalchemy as sa

revision = "f3b9d1e7a205"
down_revision = "f2a8c6d9e410"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "support_cases",
        sa.Column("escalation_level", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "support_cases",
        sa.Column("escalation_reason", sa.Text(), server_default="", nullable=False),
    )
    op.add_column("support_cases", sa.Column("escalated_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("support_cases", sa.Column("escalated_by_user_id", sa.String(36), nullable=True))
    with op.batch_alter_table("support_cases") as batch_op:
        batch_op.create_foreign_key(
            "fk_support_cases_escalated_by_user", "users",
            ["escalated_by_user_id"], ["id"], ondelete="RESTRICT",
        )
        batch_op.create_check_constraint(
            "ck_support_case_escalation_level", "escalation_level BETWEEN 0 AND 3",
        )

    if op.get_bind().dialect.name == "postgresql":
        op.execute("""
            GRANT UPDATE (
                escalation_level, escalation_reason, escalated_at,
                escalated_by_user_id, updated_at
            ) ON TABLE public.support_cases TO agency_os_app
        """)
        op.execute("""
            CREATE OR REPLACE FUNCTION agency_os_private.enforce_support_case_escalation()
            RETURNS trigger
            LANGUAGE plpgsql
            SET search_path = pg_catalog, public
            AS $function$
            BEGIN
                IF NEW.escalation_level <> OLD.escalation_level THEN
                    IF OLD.status = 'closed' OR NEW.status = 'closed' THEN
                        RAISE EXCEPTION 'closed support cases cannot be escalated';
                    END IF;
                    IF NEW.escalation_level <> OLD.escalation_level + 1
                       OR NEW.escalation_level > 3
                       OR length(btrim(NEW.escalation_reason)) < 10
                       OR NEW.escalated_at IS NULL
                       OR NEW.escalated_by_user_id IS NULL THEN
                        RAISE EXCEPTION 'support escalation must advance one level with reason and actor evidence';
                    END IF;
                ELSIF NEW.escalation_reason IS DISTINCT FROM OLD.escalation_reason
                   OR NEW.escalated_at IS DISTINCT FROM OLD.escalated_at
                   OR NEW.escalated_by_user_id IS DISTINCT FROM OLD.escalated_by_user_id THEN
                    RAISE EXCEPTION 'support escalation evidence can only change with escalation level';
                END IF;
                RETURN NEW;
            END;
            $function$
        """)
        op.execute("""
            ALTER FUNCTION agency_os_private.enforce_support_case_escalation()
            OWNER TO agency_os_migrator
        """)
        op.execute("""
            REVOKE ALL ON FUNCTION agency_os_private.enforce_support_case_escalation()
            FROM PUBLIC, agency_os_app, agency_os_worker
        """)
        op.execute("""
            CREATE TRIGGER support_case_escalation_guard
            BEFORE UPDATE OF escalation_level, escalation_reason, escalated_at, escalated_by_user_id
            ON public.support_cases
            FOR EACH ROW EXECUTE FUNCTION agency_os_private.enforce_support_case_escalation()
        """)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS support_case_escalation_guard ON public.support_cases")
        op.execute("DROP FUNCTION IF EXISTS agency_os_private.enforce_support_case_escalation()")
        op.execute("REVOKE UPDATE (escalation_level, escalation_reason, escalated_at, escalated_by_user_id) ON TABLE public.support_cases FROM agency_os_app")
    with op.batch_alter_table("support_cases") as batch_op:
        batch_op.drop_constraint("ck_support_case_escalation_level", type_="check")
        batch_op.drop_constraint("fk_support_cases_escalated_by_user", type_="foreignkey")
        batch_op.drop_column("escalated_by_user_id")
        batch_op.drop_column("escalated_at")
        batch_op.drop_column("escalation_reason")
        batch_op.drop_column("escalation_level")
