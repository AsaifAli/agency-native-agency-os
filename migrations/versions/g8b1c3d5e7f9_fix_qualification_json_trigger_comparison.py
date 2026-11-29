"""Fix JSON-safe immutability checks in qualification decision trigger.

Revision ID: g8b1c3d5e7f9
Revises: f6a9c2d4e8b1
"""
from typing import Sequence, Union

from alembic import op

revision: str = "g8b1c3d5e7f9"
down_revision: Union[str, Sequence[str], None] = "f6a9c2d4e8b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # JSON has no equality operator in PostgreSQL. Compare the JSON payload as
    # JSONB separately, and compare only scalar columns in the row expression.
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
            )
            OR NEW.score_components::jsonb IS DISTINCT FROM OLD.score_components::jsonb THEN
                RAISE EXCEPTION 'qualification evidence and scoring are immutable'
                    USING ERRCODE = '23514';
            END IF;

            IF NEW.decision IS DISTINCT FROM OLD.decision THEN
                IF OLD.decision IS NOT NULL
                   OR NEW.decision NOT IN ('accepted', 'rejected') THEN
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


def downgrade() -> None:
    # Retain the JSON-safe trigger body. Reverting it would reintroduce a
    # PostgreSQL runtime failure and the parent migration has removed the
    # legacy JSON evidence column.
    pass
