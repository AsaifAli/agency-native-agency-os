"""Use the scoped founder-authority predicate in the qualification decision guard.

The earlier revenue migration installed a trigger that directly queried
public.founder_authorities. The application role intentionally has no direct
SELECT grant on that table. This forward-only replacement preserves the
existing decision invariants while delegating the authority check to the
narrow SECURITY DEFINER predicate introduced by s8b0d2f4a6c8.
"""
from alembic import op


revision = "b3e5f7a9c1d2"
down_revision = "a8c0e2f4b6d8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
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
                NEW.confidence_score, NEW.recommendation, NEW.created_by,
                NEW.created_at
            ) IS DISTINCT FROM ROW(
                OLD.org_id, OLD.workspace_id, OLD.lead_id, OLD.score,
                OLD.confidence_score, OLD.recommendation, OLD.created_by,
                OLD.created_at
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
                   OR agency_os_private.user_has_founder_authority(
                       NEW.org_id, actor_id
                   ) IS NOT TRUE THEN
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
        REVOKE ALL ON FUNCTION
            agency_os_private.enforce_lead_qualification_decision()
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: restoring the direct founder_authorities "
        "table lookup would conflict with the restricted runtime privilege boundary."
    )
