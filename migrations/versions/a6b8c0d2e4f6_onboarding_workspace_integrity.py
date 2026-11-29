"""Enforce same-workspace parent integrity for client onboarding.

Revision ID: a6b8c0d2e4f6
Revises: f4c0e2a6b8d1
"""
from alembic import op
import sqlalchemy as sa

revision = "a6b8c0d2e4f6"
down_revision = "f4c0e2a6b8d1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM public.client_onboardings o
                LEFT JOIN public.clients c
                  ON c.org_id = o.org_id
                 AND c.workspace_id = o.workspace_id
                 AND c.id = o.client_id
                WHERE c.id IS NULL
            ) THEN
                RAISE EXCEPTION 'client_onboardings contains a cross-workspace client reference';
            END IF;
            IF EXISTS (
                SELECT 1 FROM public.contract_records c
                LEFT JOIN public.clients cl
                  ON cl.org_id = c.org_id
                 AND cl.workspace_id = c.workspace_id
                 AND cl.id = c.client_id
                WHERE cl.id IS NULL
            ) THEN
                RAISE EXCEPTION 'contract_records contains a cross-workspace client reference';
            END IF;
            IF EXISTS (
                SELECT 1 FROM public.client_onboardings o
                LEFT JOIN public.contract_records c
                  ON c.org_id = o.org_id
                 AND c.workspace_id = o.workspace_id
                 AND c.id = o.contract_id
                 AND c.client_id = o.client_id
                WHERE c.id IS NULL
            ) THEN
                RAISE EXCEPTION 'client_onboardings contains a contract/client mismatch or cross-workspace reference';
            END IF;
            IF EXISTS (
                SELECT 1 FROM public.client_onboardings o
                LEFT JOIN public.projects p
                  ON p.org_id = o.org_id
                 AND p.workspace_id = o.workspace_id
                 AND p.id = o.project_id
                WHERE o.project_id IS NOT NULL AND p.id IS NULL
            ) THEN
                RAISE EXCEPTION 'client_onboardings contains a cross-workspace project reference';
            END IF;
            IF EXISTS (
                SELECT 1 FROM public.client_onboardings o
                LEFT JOIN public.approvals a
                  ON a.org_id = o.org_id
                 AND a.workspace_id = o.workspace_id
                 AND a.id = o.approval_id
                WHERE o.approval_id IS NOT NULL AND a.id IS NULL
            ) THEN
                RAISE EXCEPTION 'client_onboardings contains a cross-workspace approval reference';
            END IF;
            IF EXISTS (
                SELECT 1 FROM public.onboarding_checklist_items i
                LEFT JOIN public.client_onboardings o
                  ON o.org_id = i.org_id
                 AND o.workspace_id = i.workspace_id
                 AND o.id = i.onboarding_id
                WHERE o.id IS NULL
            ) THEN
                RAISE EXCEPTION 'onboarding_checklist_items contains a cross-workspace parent reference';
            END IF;
        END
        $$;
    """)

    op.create_unique_constraint(
        "uq_contract_records_scope_client", "contract_records",
        ["org_id", "workspace_id", "id", "client_id"],
    )
    op.create_unique_constraint(
        "uq_client_onboardings_scope_id", "client_onboardings",
        ["org_id", "workspace_id", "id"],
    )
    op.create_foreign_key(
        "fk_contract_records_client_scope", "contract_records", "clients",
        ["org_id", "workspace_id", "client_id"],
        ["org_id", "workspace_id", "id"], ondelete="RESTRICT",
    )
    op.create_unique_constraint(
        "uq_onboarding_checklist_scope_id", "onboarding_checklist_items",
        ["org_id", "workspace_id", "id"],
    )
    op.create_foreign_key(
        "fk_onboardings_client_scope", "client_onboardings", "clients",
        ["org_id", "workspace_id", "client_id"],
        ["org_id", "workspace_id", "id"], ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_onboardings_contract_client_scope", "client_onboardings", "contract_records",
        ["org_id", "workspace_id", "contract_id", "client_id"],
        ["org_id", "workspace_id", "id", "client_id"], ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_onboardings_project_scope", "client_onboardings", "projects",
        ["org_id", "workspace_id", "project_id"],
        ["org_id", "workspace_id", "id"], ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_onboardings_approval_scope", "client_onboardings", "approvals",
        ["org_id", "workspace_id", "approval_id"],
        ["org_id", "workspace_id", "id"], ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_onboarding_checklist_parent_scope", "onboarding_checklist_items",
        "client_onboardings",
        ["org_id", "workspace_id", "onboarding_id"],
        ["org_id", "workspace_id", "id"], ondelete="CASCADE",
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.drop_constraint(
        "fk_onboarding_checklist_parent_scope", "onboarding_checklist_items",
        type_="foreignkey",
    )
    op.drop_constraint("fk_onboardings_approval_scope", "client_onboardings", type_="foreignkey")
    op.drop_constraint("fk_onboardings_project_scope", "client_onboardings", type_="foreignkey")
    op.drop_constraint("fk_onboardings_contract_client_scope", "client_onboardings", type_="foreignkey")
    op.drop_constraint("fk_contract_records_client_scope", "contract_records", type_="foreignkey")
    op.drop_constraint("uq_contract_records_scope_client", "contract_records", type_="unique")
    op.drop_constraint("fk_onboardings_client_scope", "client_onboardings", type_="foreignkey")
    op.drop_constraint("uq_onboarding_checklist_scope_id", "onboarding_checklist_items", type_="unique")
    op.drop_constraint("uq_client_onboardings_scope_id", "client_onboardings", type_="unique")
