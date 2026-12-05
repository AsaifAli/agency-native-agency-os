"""Add workspace-scoped lead attribution and explainable qualification.

Revision ID: z7a1c9e3f5b2
Revises: z6f1b3d8a2c5
"""
from alembic import op
import sqlalchemy as sa

revision = "z7a1c9e3f5b2"
down_revision = "z6f1b3d8a2c5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    op.create_table(
        "lead_attribution_touchpoints",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("lead_id", sa.String(36), nullable=False),
        sa.Column("idempotency_key", sa.String(160), nullable=False),
        sa.Column("source", sa.String(120), nullable=False),
        sa.Column("medium", sa.String(80), nullable=False, server_default=""),
        sa.Column("campaign", sa.String(160), nullable=False, server_default=""),
        sa.Column("campaign_id", sa.String(160), nullable=False, server_default=""),
        sa.Column("referrer_url", sa.String(500), nullable=False, server_default=""),
        sa.Column("landing_page_url", sa.String(500), nullable=False, server_default=""),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "lead_id"],
            ["leads.org_id", "leads.workspace_id", "leads.id"],
            ondelete="CASCADE", name="fk_lead_attribution_lead_scope",
        ),
        sa.UniqueConstraint("org_id", "workspace_id", "lead_id", "idempotency_key", name="uq_lead_attribution_idempotency"),
        sa.CheckConstraint("length(trim(source)) > 0", name="ck_lead_attribution_source_nonempty"),
    )
    op.create_index("ix_lead_attribution_scope_lead_time", "lead_attribution_touchpoints", ["org_id", "workspace_id", "lead_id", "occurred_at"])
    op.create_index("ix_lead_attribution_touchpoints_org_id", "lead_attribution_touchpoints", ["org_id"])
    op.create_index("ix_lead_attribution_touchpoints_workspace_id", "lead_attribution_touchpoints", ["workspace_id"])
    op.create_index("ix_lead_attribution_touchpoints_lead_id", "lead_attribution_touchpoints", ["lead_id"])

    op.create_table(
        "lead_qualification_assessments",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("lead_id", sa.String(36), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("confidence_score", sa.Integer(), nullable=False),
        sa.Column("recommendation", sa.String(24), nullable=False),
        sa.Column("score_components", sa.JSON(), nullable=False),
        sa.Column("decision", sa.String(16), nullable=True),
        sa.Column("rationale", sa.Text(), nullable=False, server_default=""),
        sa.Column("decided_by_user_id", sa.String(36), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"], ondelete="CASCADE", name="fk_lead_qualification_workspace_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "lead_id"], ["leads.org_id", "leads.workspace_id", "leads.id"], ondelete="CASCADE", name="fk_lead_qualification_lead_scope"),
        sa.ForeignKeyConstraint(["decided_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="RESTRICT"),
        sa.UniqueConstraint("org_id", "workspace_id", "id", name="uq_lead_qualification_scope_id"),
        sa.UniqueConstraint("org_id", "workspace_id", "lead_id", "id", name="uq_lead_qualification_scope_lead_id"),
        sa.CheckConstraint("score BETWEEN 0 AND 100", name="ck_lead_qualification_score"),
        sa.CheckConstraint("confidence_score BETWEEN 0 AND 100", name="ck_lead_qualification_confidence"),
        sa.CheckConstraint("recommendation IN ('qualified','review_required','not_qualified')", name="ck_lead_qualification_recommendation"),
        sa.CheckConstraint("decision IS NULL OR decision IN ('accepted','rejected')", name="ck_lead_qualification_decision"),
        sa.CheckConstraint("(decision IS NULL AND decided_by_user_id IS NULL AND decided_at IS NULL) OR (decision IS NOT NULL AND decided_by_user_id IS NOT NULL AND decided_at IS NOT NULL)", name="ck_lead_qualification_decision_metadata"),
    )
    op.create_index("ix_lead_qualification_scope_lead_created", "lead_qualification_assessments", ["org_id", "workspace_id", "lead_id", "created_at"])

    with op.batch_alter_table("lead_research_records") as batch:
        batch.create_unique_constraint("uq_lead_research_scope_lead_id", ["org_id", "workspace_id", "lead_id", "id"])
        batch.create_foreign_key("fk_lead_research_lead_scope", "leads", ["org_id", "workspace_id", "lead_id"], ["org_id", "workspace_id", "id"], ondelete="CASCADE")

    mismatched = bind.execute(sa.text("""
        SELECT count(*) FROM lead_research_records r
        LEFT JOIN leads l
          ON l.id = r.lead_id AND l.org_id = r.org_id AND l.workspace_id = r.workspace_id
        WHERE l.id IS NULL
    """)).scalar_one()
    if mismatched:
        raise RuntimeError(f"Cannot add qualification evidence: {mismatched} research rows have inconsistent workspace ownership")

    op.create_table(
        "lead_qualification_evidence",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("lead_id", sa.String(36), nullable=False),
        sa.Column("assessment_id", sa.String(36), nullable=False),
        sa.Column("research_record_id", sa.String(36), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "lead_id", "assessment_id"], ["lead_qualification_assessments.org_id", "lead_qualification_assessments.workspace_id", "lead_qualification_assessments.lead_id", "lead_qualification_assessments.id"], ondelete="CASCADE", name="fk_lead_qualification_evidence_assessment_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "lead_id", "research_record_id"], ["lead_research_records.org_id", "lead_research_records.workspace_id", "lead_research_records.lead_id", "lead_research_records.id"], ondelete="RESTRICT", name="fk_lead_qualification_evidence_research_scope"),
        sa.UniqueConstraint("org_id", "workspace_id", "assessment_id", "research_record_id", name="uq_lead_qualification_evidence_pair"),
        sa.UniqueConstraint("org_id", "workspace_id", "assessment_id", "position", name="uq_lead_qualification_evidence_position"),
        sa.CheckConstraint("position >= 0", name="ck_lead_qualification_evidence_position"),
    )
    op.create_index("ix_lead_qualification_evidence_research", "lead_qualification_evidence", ["org_id", "workspace_id", "research_record_id"])

    if bind.dialect.name != "postgresql":
        return
    tables = ("lead_attribution_touchpoints", "lead_qualification_assessments", "lead_qualification_evidence")
    for table in tables:
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE POLICY tenant_isolation ON public.{table}
            USING (agency_os_private.user_has_workspace_access(
                org_id, workspace_id,
                nullif(current_setting('agency_os.user_id', true), '')
            ))
            WITH CHECK (agency_os_private.user_has_workspace_access(
                org_id, workspace_id,
                nullif(current_setting('agency_os.user_id', true), '')
            ))
        """)
        op.execute(f"REVOKE ALL ON TABLE public.{table} FROM PUBLIC, agency_os_app, agency_os_worker")
    op.execute("GRANT SELECT, INSERT ON TABLE public.lead_attribution_touchpoints TO agency_os_app")
    op.execute("GRANT SELECT, INSERT ON TABLE public.lead_qualification_assessments TO agency_os_app")
    op.execute("GRANT UPDATE (decision, rationale, decided_by_user_id, decided_at) ON TABLE public.lead_qualification_assessments TO agency_os_app")
    op.execute("GRANT SELECT, INSERT ON TABLE public.lead_qualification_evidence TO agency_os_app")
    op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.lead_attribution_touchpoints FROM PUBLIC, agency_os_app, agency_os_worker")
    op.execute("REVOKE UPDATE, DELETE ON TABLE public.lead_qualification_evidence FROM PUBLIC, agency_os_app, agency_os_worker")
    op.execute("REVOKE UPDATE, DELETE ON TABLE public.lead_research_records FROM PUBLIC, agency_os_app, agency_os_worker")
    op.execute("GRANT SELECT, INSERT ON TABLE public.lead_research_records TO agency_os_app")
    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.reject_revenue_append_only_mutation()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public
        AS $function$
        BEGIN
            RAISE EXCEPTION 'revenue evidence records are append-only' USING ERRCODE = '55000';
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION agency_os_private.reject_revenue_append_only_mutation() OWNER TO agency_os_migrator")
    op.execute("REVOKE ALL ON FUNCTION agency_os_private.reject_revenue_append_only_mutation() FROM PUBLIC, agency_os_app, agency_os_worker")
    op.execute("""
        CREATE TRIGGER lead_attribution_append_only
        BEFORE UPDATE OR DELETE ON public.lead_attribution_touchpoints
        FOR EACH ROW EXECUTE FUNCTION agency_os_private.reject_revenue_append_only_mutation()
    """)
    op.execute("""
        CREATE TRIGGER lead_qualification_evidence_append_only
        BEFORE UPDATE OR DELETE ON public.lead_qualification_evidence
        FOR EACH ROW EXECUTE FUNCTION agency_os_private.reject_revenue_append_only_mutation()
    """)
    op.execute("""
        CREATE TRIGGER lead_research_records_append_only
        BEFORE UPDATE OR DELETE ON public.lead_research_records
        FOR EACH ROW EXECUTE FUNCTION agency_os_private.reject_revenue_append_only_mutation()
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.enforce_lead_qualification_decision()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public
        AS $function$
        DECLARE actor_id text;
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'qualification assessments are append-only' USING ERRCODE = '23514';
            END IF;
            IF ROW(NEW.org_id, NEW.workspace_id, NEW.lead_id, NEW.score,
                   NEW.confidence_score, NEW.recommendation, NEW.created_by, NEW.created_at)
               IS DISTINCT FROM
               ROW(OLD.org_id, OLD.workspace_id, OLD.lead_id, OLD.score,
                   OLD.confidence_score, OLD.recommendation, OLD.created_by, OLD.created_at)
               OR NEW.score_components::jsonb IS DISTINCT FROM OLD.score_components::jsonb THEN
                RAISE EXCEPTION 'qualification evidence and scoring are immutable' USING ERRCODE = '23514';
            END IF;
            IF NEW.decision IS DISTINCT FROM OLD.decision THEN
                IF OLD.decision IS NOT NULL OR NEW.decision NOT IN ('accepted', 'rejected') THEN
                    RAISE EXCEPTION 'founder decision is immutable once recorded' USING ERRCODE = '23514';
                END IF;
                actor_id := nullif(current_setting('agency_os.user_id', true), '');
                IF actor_id IS NULL OR NEW.decided_by_user_id IS DISTINCT FROM actor_id
                   OR NEW.decided_at IS NULL OR length(btrim(NEW.rationale)) < 5
                   OR NOT EXISTS (
                       SELECT 1 FROM public.founder_authorities fa
                       WHERE fa.org_id = NEW.org_id AND fa.user_id = actor_id AND fa.active IS TRUE
                   ) THEN
                    RAISE EXCEPTION 'active founder authority required for qualification decision' USING ERRCODE = '42501';
                END IF;
            ELSIF ROW(NEW.rationale, NEW.decided_by_user_id, NEW.decided_at)
                  IS DISTINCT FROM ROW(OLD.rationale, OLD.decided_by_user_id, OLD.decided_at) THEN
                RAISE EXCEPTION 'decision metadata can only change with the initial founder decision' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $function$
    """)
    op.execute("ALTER FUNCTION agency_os_private.enforce_lead_qualification_decision() OWNER TO agency_os_migrator")
    op.execute("REVOKE ALL ON FUNCTION agency_os_private.enforce_lead_qualification_decision() FROM PUBLIC, agency_os_app, agency_os_worker")
    op.execute("""
        CREATE TRIGGER lead_qualification_decision_guard
        BEFORE UPDATE OR DELETE ON public.lead_qualification_assessments
        FOR EACH ROW EXECUTE FUNCTION agency_os_private.enforce_lead_qualification_decision()
    """)


def downgrade() -> None:
    raise RuntimeError("Unsafe downgrade refused: revenue attribution and qualification evidence are immutable audit records; use an approved retention workflow.")
