"""Enforce same-client contract and project links for support and invoices.

Revision ID: a7c9e1b3d5f7
Revises: a6b8c0d2e4f6
"""
from alembic import op
import sqlalchemy as sa

revision = "a7c9e1b3d5f7"
down_revision = "a6b8c0d2e4f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # Refuse to hide historical inconsistencies behind new constraints.
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM public.client_onboardings o
                LEFT JOIN public.projects p
                  ON p.org_id = o.org_id AND p.workspace_id = o.workspace_id
                 AND p.id = o.project_id AND p.client_id = o.client_id
                WHERE o.project_id IS NOT NULL AND p.id IS NULL
            ) THEN
                RAISE EXCEPTION 'client_onboardings contains project/client scope mismatches';
            END IF;
            IF EXISTS (
                SELECT 1
                FROM public.support_cases s
                LEFT JOIN public.contract_records c
                  ON c.org_id = s.org_id AND c.workspace_id = s.workspace_id
                 AND c.id = s.contract_id AND c.client_id = s.client_id
                WHERE c.id IS NULL
            ) THEN
                RAISE EXCEPTION 'support_cases contains contract/client scope mismatches';
            END IF;
            IF EXISTS (
                SELECT 1
                FROM public.support_cases s
                LEFT JOIN public.projects p
                  ON p.org_id = s.org_id AND p.workspace_id = s.workspace_id
                 AND p.id = s.project_id AND p.client_id = s.client_id
                WHERE s.project_id IS NOT NULL AND p.id IS NULL
            ) THEN
                RAISE EXCEPTION 'support_cases contains project/client scope mismatches';
            END IF;
            IF EXISTS (
                SELECT 1
                FROM public.invoice_records i
                LEFT JOIN public.contract_records c
                  ON c.org_id = i.org_id AND c.workspace_id = i.workspace_id
                 AND c.id = i.contract_id AND c.client_id = i.client_id
                WHERE c.id IS NULL
            ) THEN
                RAISE EXCEPTION 'invoice_records contains contract/client scope mismatches';
            END IF;
            IF EXISTS (
                SELECT 1
                FROM public.invoice_records i
                LEFT JOIN public.projects p
                  ON p.org_id = i.org_id AND p.workspace_id = i.workspace_id
                 AND p.id = i.project_id AND p.client_id = i.client_id
                WHERE i.project_id IS NOT NULL AND p.id IS NULL
            ) THEN
                RAISE EXCEPTION 'invoice_records contains project/client scope mismatches';
            END IF;
        END
        $$;
    """)

    op.drop_constraint("fk_support_cases_contract_scope", "support_cases", type_="foreignkey")
    op.drop_constraint("fk_support_cases_project_scope", "support_cases", type_="foreignkey")
    op.create_unique_constraint(
        "uq_projects_scope_client", "projects",
        ["org_id", "workspace_id", "id", "client_id"],
    )
    op.drop_constraint("fk_onboardings_project_scope", "client_onboardings", type_="foreignkey")
    op.create_foreign_key(
        "fk_onboardings_project_client_scope", "client_onboardings", "projects",
        ["org_id", "workspace_id", "project_id", "client_id"],
        ["org_id", "workspace_id", "id", "client_id"], ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_support_cases_contract_client_scope", "support_cases", "contract_records",
        ["org_id", "workspace_id", "contract_id", "client_id"],
        ["org_id", "workspace_id", "id", "client_id"], ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_support_cases_project_client_scope", "support_cases", "projects",
        ["org_id", "workspace_id", "project_id", "client_id"],
        ["org_id", "workspace_id", "id", "client_id"], ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_invoice_records_contract_client_scope", "invoice_records", "contract_records",
        ["org_id", "workspace_id", "contract_id", "client_id"],
        ["org_id", "workspace_id", "id", "client_id"], ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_invoice_records_project_client_scope", "invoice_records", "projects",
        ["org_id", "workspace_id", "project_id", "client_id"],
        ["org_id", "workspace_id", "id", "client_id"], ondelete="RESTRICT",
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.drop_constraint(
        "fk_onboardings_project_client_scope", "client_onboardings", type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_onboardings_project_scope", "client_onboardings", "projects",
        ["org_id", "workspace_id", "project_id"],
        ["org_id", "workspace_id", "id"], ondelete="RESTRICT",
    )
    op.drop_constraint(
        "fk_invoice_records_project_client_scope", "invoice_records", type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_support_cases_project_scope", "support_cases", "projects",
        ["org_id", "workspace_id", "project_id"],
        ["org_id", "workspace_id", "id"], ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_support_cases_contract_scope", "support_cases", "contract_records",
        ["org_id", "workspace_id", "contract_id"],
        ["org_id", "workspace_id", "id"], ondelete="RESTRICT",
    )
    op.drop_constraint(
        "fk_invoice_records_contract_client_scope", "invoice_records", type_="foreignkey",
    )
    op.drop_constraint(
        "fk_support_cases_project_client_scope", "support_cases", type_="foreignkey",
    )
    op.drop_constraint(
        "fk_support_cases_contract_client_scope", "support_cases", type_="foreignkey",
    )
    op.drop_constraint("uq_projects_scope_client", "projects", type_="unique")
