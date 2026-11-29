"""Add evidence-backed, founder-decided lead qualification assessments.

Revision ID: e2f4a6c8d0b2
Revises: d8e0f2a4c6b8
"""
from alembic import op
import sqlalchemy as sa

revision = "e2f4a6c8d0b2"
down_revision = "d8e0f2a4c6b8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "lead_qualification_assessments",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("lead_id", sa.String(36), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("confidence_score", sa.Integer(), nullable=False),
        sa.Column("recommendation", sa.String(24), nullable=False),
        sa.Column("score_components", sa.JSON(), nullable=False),
        sa.Column("research_record_ids", sa.JSON(), nullable=False),
        sa.Column("decision", sa.String(16), nullable=True),
        sa.Column("rationale", sa.Text(), nullable=False, server_default=""),
        sa.Column("decided_by_user_id", sa.String(36), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"],
            ondelete="CASCADE", name="fk_lead_qualification_workspace_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "lead_id"],
            ["leads.org_id", "leads.workspace_id", "leads.id"],
            ondelete="CASCADE", name="fk_lead_qualification_lead_scope",
        ),
        sa.ForeignKeyConstraint(["decided_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="RESTRICT"),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "id",
            name="uq_lead_qualification_scope_id",
        ),
        sa.CheckConstraint("score BETWEEN 0 AND 100", name="ck_lead_qualification_score"),
        sa.CheckConstraint(
            "confidence_score BETWEEN 0 AND 100",
            name="ck_lead_qualification_confidence",
        ),
        sa.CheckConstraint(
            "recommendation IN ('qualified','review_required','not_qualified')",
            name="ck_lead_qualification_recommendation",
        ),
        sa.CheckConstraint(
            "decision IS NULL OR decision IN ('accepted','rejected')",
            name="ck_lead_qualification_decision",
        ),
        sa.CheckConstraint(
            "(decision IS NULL AND decided_by_user_id IS NULL AND decided_at IS NULL) OR "
            "(decision IS NOT NULL AND decided_by_user_id IS NOT NULL AND decided_at IS NOT NULL)",
            name="ck_lead_qualification_decision_metadata",
        ),
    )
    op.create_index(
        "ix_lead_qualification_scope_lead_created",
        "lead_qualification_assessments",
        ["org_id", "workspace_id", "lead_id", "created_at"],
    )

    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute(
        "ALTER TABLE public.lead_qualification_assessments ENABLE ROW LEVEL SECURITY"
    )
    op.execute(
        "ALTER TABLE public.lead_qualification_assessments FORCE ROW LEVEL SECURITY"
    )
    predicate = """(
        agency_os_private.user_has_workspace_access(
            org_id, workspace_id,
            nullif(current_setting('agency_os.user_id', true), '')
        )
    )"""
    op.execute(
        "CREATE POLICY tenant_isolation ON public.lead_qualification_assessments "
        f"USING {predicate} WITH CHECK {predicate}"
    )
    op.execute(
        "REVOKE ALL ON TABLE public.lead_qualification_assessments "
        "FROM PUBLIC, agency_os_app, agency_os_worker"
    )
    op.execute(
        "GRANT SELECT, INSERT ON TABLE public.lead_qualification_assessments "
        "TO agency_os_app"
    )
    op.execute(
        "GRANT UPDATE (decision, rationale, decided_by_user_id, decided_at) "
        "ON TABLE public.lead_qualification_assessments TO agency_os_app"
    )

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.enforce_lead_qualification_decision()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, public
        AS $function$
        DECLARE
            actor_id text;
        BEGIN
            IF ROW(
                NEW.org_id, NEW.workspace_id, NEW.lead_id, NEW.score,
                NEW.confidence_score, NEW.recommendation, NEW.score_components,
                NEW.research_record_ids, NEW.created_by, NEW.created_at
            ) IS DISTINCT FROM ROW(
                OLD.org_id, OLD.workspace_id, OLD.lead_id, OLD.score,
                OLD.confidence_score, OLD.recommendation, OLD.score_components,
                OLD.research_record_ids, OLD.created_by, OLD.created_at
            ) THEN
                RAISE EXCEPTION 'qualification evidence and scoring are immutable'
                    USING ERRCODE = '23514';
            END IF;

            IF NEW.decision IS DISTINCT FROM OLD.decision THEN
                IF OLD.decision IS NOT NULL OR NEW.decision NOT IN ('accepted', 'rejected') THEN
                    RAISE EXCEPTION 'founder decision is immutable once recorded'
                        USING ERRCODE = '23514';
                END IF;
                actor_id := nullif(current_setting('agency_os.user_id', true), '');
                IF actor_id IS NULL
                   OR NEW.decided_by_user_id IS DISTINCT FROM actor_id
                   OR NEW.decided_at IS NULL
                   OR length(btrim(NEW.rationale)) < 5
                   OR NOT EXISTS (
                       SELECT 1 FROM public.founder_authorities fa
                        WHERE fa.org_id = NEW.org_id
                          AND fa.user_id = actor_id
                          AND fa.active IS TRUE
                   ) THEN
                    RAISE EXCEPTION 'active founder authority required for qualification decision'
                        USING ERRCODE = '42501';
                END IF;
            ELSIF ROW(NEW.rationale, NEW.decided_by_user_id, NEW.decided_at)
                  IS DISTINCT FROM ROW(OLD.rationale, OLD.decided_by_user_id, OLD.decided_at) THEN
                RAISE EXCEPTION 'decision metadata can only change with the initial founder decision'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.enforce_lead_qualification_decision()
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION agency_os_private.enforce_lead_qualification_decision()
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        CREATE TRIGGER lead_qualification_decision_guard
        BEFORE UPDATE OR DELETE ON public.lead_qualification_assessments
        FOR EACH ROW
        EXECUTE FUNCTION agency_os_private.enforce_lead_qualification_decision()
    """)


def downgrade() -> None:
    bind = op.get_bind()
    has_records = bind.execute(
        sa.text("SELECT EXISTS (SELECT 1 FROM lead_qualification_assessments)")
    ).scalar_one()
    if has_records:
        raise RuntimeError(
            "Unsafe downgrade refused: qualification records exist; preserve and "
            "export them through an approved retention workflow before rollback."
        )
    if bind.dialect.name == "postgresql":
        op.execute(
            "DROP TRIGGER IF EXISTS lead_qualification_decision_guard "
            "ON public.lead_qualification_assessments"
        )
        op.execute(
            "DROP FUNCTION IF EXISTS "
            "agency_os_private.enforce_lead_qualification_decision()"
        )
    op.drop_index(
        "ix_lead_qualification_scope_lead_created",
        table_name="lead_qualification_assessments",
    )
    op.drop_table("lead_qualification_assessments")
