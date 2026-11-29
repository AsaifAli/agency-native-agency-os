"""Normalize qualification evidence into immutable, same-lead relational links.

Revision ID: f6a9c2d4e8b1
Revises: e2f4a6c8d0b2
"""
from __future__ import annotations

import json
import uuid
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "f6a9c2d4e8b1"
down_revision: Union[str, Sequence[str], None] = "e2f4a6c8d0b2"
branch_labels = None
depends_on = None


def _rows(connection, statement, params=None):
    return connection.execute(sa.text(statement), params or {}).mappings().all()


def upgrade() -> None:
    bind = op.get_bind()

    mismatched = bind.execute(sa.text("""
        SELECT count(*) FROM lead_research_records r
        LEFT JOIN leads l
          ON l.id = r.lead_id
         AND l.org_id = r.org_id
         AND l.workspace_id = r.workspace_id
        WHERE l.id IS NULL
    """)).scalar_one()
    if mismatched:
        raise RuntimeError(
            f"Cannot normalize qualification evidence: {mismatched} research rows "
            "have inconsistent org/workspace/lead ownership."
        )

    assessments = _rows(bind, """
        SELECT id, org_id, workspace_id, lead_id, research_record_ids
        FROM lead_qualification_assessments
        ORDER BY created_at, id
    """)
    evidence_to_insert = []
    for assessment in assessments:
        raw_ids = assessment["research_record_ids"]
        if isinstance(raw_ids, str):
            raw_ids = json.loads(raw_ids)
        if not isinstance(raw_ids, list) or len(raw_ids) != len(set(raw_ids)):
            raise RuntimeError(
                f"Cannot backfill assessment {assessment['id']}: malformed or duplicate evidence IDs."
            )
        for position, research_id in enumerate(raw_ids):
            found = bind.execute(sa.text("""
                SELECT 1 FROM lead_research_records
                 WHERE id = :research_id
                   AND org_id = :org_id
                   AND workspace_id = :workspace_id
                   AND lead_id = :lead_id
            """), {
                "research_id": research_id,
                "org_id": assessment["org_id"],
                "workspace_id": assessment["workspace_id"],
                "lead_id": assessment["lead_id"],
            }).scalar_one_or_none()
            if found is None:
                raise RuntimeError(
                    f"Cannot backfill assessment {assessment['id']}: evidence "
                    f"{research_id} is missing or belongs to another scope."
                )
            evidence_to_insert.append({
                "id": str(uuid.uuid4()),
                "org_id": assessment["org_id"],
                "workspace_id": assessment["workspace_id"],
                "lead_id": assessment["lead_id"],
                "assessment_id": assessment["id"],
                "research_record_id": research_id,
                "position": position,
            })

    with op.batch_alter_table("lead_research_records") as batch:
        batch.create_unique_constraint(
            "uq_lead_research_scope_lead_id",
            ["org_id", "workspace_id", "lead_id", "id"],
        )
        batch.create_foreign_key(
            "fk_lead_research_lead_scope", "leads",
            ["org_id", "workspace_id", "lead_id"],
            ["org_id", "workspace_id", "id"], ondelete="CASCADE",
        )
    with op.batch_alter_table("lead_qualification_assessments") as batch:
        batch.create_unique_constraint(
            "uq_lead_qualification_scope_lead_id",
            ["org_id", "workspace_id", "lead_id", "id"],
        )

    op.create_table(
        "lead_qualification_evidence",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("lead_id", sa.String(36), nullable=False),
        sa.Column("assessment_id", sa.String(36), nullable=False),
        sa.Column("research_record_id", sa.String(36), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "lead_id", "assessment_id"],
            ["lead_qualification_assessments.org_id",
             "lead_qualification_assessments.workspace_id",
             "lead_qualification_assessments.lead_id",
             "lead_qualification_assessments.id"],
            ondelete="CASCADE",
            name="fk_lead_qualification_evidence_assessment_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "lead_id", "research_record_id"],
            ["lead_research_records.org_id", "lead_research_records.workspace_id",
             "lead_research_records.lead_id", "lead_research_records.id"],
            ondelete="RESTRICT",
            name="fk_lead_qualification_evidence_research_scope",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "assessment_id", "research_record_id",
            name="uq_lead_qualification_evidence_pair",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "assessment_id", "position",
            name="uq_lead_qualification_evidence_position",
        ),
        sa.CheckConstraint("position >= 0", name="ck_lead_qualification_evidence_position"),
    )
    op.create_index(
        "ix_lead_qualification_evidence_research",
        "lead_qualification_evidence",
        ["org_id", "workspace_id", "research_record_id"],
    )
    if evidence_to_insert:
        bind.execute(
            sa.text("""
                INSERT INTO lead_qualification_evidence
                    (id, org_id, workspace_id, lead_id, assessment_id,
                     research_record_id, position)
                VALUES
                    (:id, :org_id, :workspace_id, :lead_id, :assessment_id,
                     :research_record_id, :position)
            """),
            evidence_to_insert,
        )

    op.drop_column("lead_qualification_assessments", "research_record_ids")

    if bind.dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.enforce_lead_qualification_decision()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, public
        AS $function$
        DECLARE
            actor_id text;
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'qualification assessments are append-only'
                    USING ERRCODE = '23514';
            END IF;

            IF ROW(
                NEW.org_id, NEW.workspace_id, NEW.lead_id, NEW.score,
                NEW.confidence_score, NEW.recommendation,
                NEW.created_by, NEW.created_at
            ) IS DISTINCT FROM ROW(
                OLD.org_id, OLD.workspace_id, OLD.lead_id, OLD.score,
                OLD.confidence_score, OLD.recommendation,
                OLD.created_by, OLD.created_at
            ) OR NEW.score_components::jsonb IS DISTINCT FROM OLD.score_components::jsonb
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
        CREATE OR REPLACE FUNCTION agency_os_private.reject_lead_research_update()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, public
        AS $function$
        BEGIN
            RAISE EXCEPTION 'lead research records are append-only'
                USING ERRCODE = '23514';
        END;
        $function$
    """)
    op.execute("""
        CREATE TRIGGER lead_research_records_append_only
        BEFORE UPDATE OR DELETE ON public.lead_research_records
        FOR EACH ROW EXECUTE FUNCTION agency_os_private.reject_lead_research_update()
    """)
    op.execute("""
        REVOKE UPDATE, DELETE ON TABLE public.lead_research_records
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        GRANT SELECT, INSERT ON TABLE public.lead_research_records TO agency_os_app
    """)
    op.execute(
        "ALTER TABLE public.lead_qualification_evidence ENABLE ROW LEVEL SECURITY"
    )
    op.execute(
        "ALTER TABLE public.lead_qualification_evidence FORCE ROW LEVEL SECURITY"
    )
    predicate = """(
        agency_os_private.user_has_workspace_access(
            org_id, workspace_id,
            nullif(current_setting('agency_os.user_id', true), '')
        )
    )"""
    op.execute(
        "CREATE POLICY tenant_isolation ON public.lead_qualification_evidence "
        f"USING {predicate} WITH CHECK {predicate}"
    )
    op.execute("""
        REVOKE ALL ON TABLE public.lead_qualification_evidence
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        GRANT SELECT, INSERT ON TABLE public.lead_qualification_evidence
        TO agency_os_app
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.reject_lead_qualification_evidence_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, public
        AS $function$
        BEGIN
            RAISE EXCEPTION 'lead qualification evidence is append-only'
                USING ERRCODE = '23514';
        END;
        $function$
    """)
    op.execute("""
        CREATE TRIGGER lead_qualification_evidence_append_only
        BEFORE UPDATE OR DELETE ON public.lead_qualification_evidence
        FOR EACH ROW EXECUTE FUNCTION agency_os_private.reject_lead_qualification_evidence_mutation()
    """)


def downgrade() -> None:
    bind = op.get_bind()
    has_assessments = bind.execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM lead_qualification_assessments)"
    )).scalar_one()
    has_evidence = bind.execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM lead_qualification_evidence)"
    )).scalar_one()
    if has_assessments or has_evidence:
        raise RuntimeError(
            "Unsafe downgrade refused: qualification assessments/evidence exist; "
            "preserve them through an approved retention workflow before rollback."
        )
    if bind.dialect.name == "postgresql":
        op.execute(
            "DROP TRIGGER IF EXISTS lead_research_records_append_only "
            "ON public.lead_research_records"
        )
        op.execute(
            "DROP TRIGGER IF EXISTS lead_qualification_evidence_append_only "
            "ON public.lead_qualification_evidence"
        )
        op.execute(
            "DROP FUNCTION IF EXISTS agency_os_private.reject_lead_qualification_evidence_mutation()"
        )
        op.execute(
            "DROP FUNCTION IF EXISTS agency_os_private.reject_lead_research_update()"
        )
        op.execute(
            "DROP POLICY IF EXISTS tenant_isolation ON public.lead_qualification_evidence"
        )
    op.drop_index(
        "ix_lead_qualification_evidence_research",
        table_name="lead_qualification_evidence",
    )
    op.drop_table("lead_qualification_evidence")
    with op.batch_alter_table("lead_qualification_assessments") as batch:
        batch.add_column(sa.Column("research_record_ids", sa.JSON(), nullable=False, server_default="[]"))
        batch.drop_constraint("uq_lead_qualification_scope_lead_id", type_="unique")
    with op.batch_alter_table("lead_research_records") as batch:
        batch.drop_constraint("fk_lead_research_lead_scope", type_="foreignkey")
        batch.drop_constraint("uq_lead_research_scope_lead_id", type_="unique")
