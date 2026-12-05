"""Add append-only, workspace-scoped founder review records for orphan candidates."""
from alembic import op
import sqlalchemy as sa


revision = "u6b8d0f2a4c6"
down_revision = "u5a7c9e1b3d5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_red_team_evidence_orphan_candidates_scope_id",
        "red_team_evidence_orphan_candidates",
        ["org_id", "workspace_id", "id"],
    )
    op.create_table(
        "red_team_evidence_orphan_reviews",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("candidate_id", sa.String(36), nullable=False),
        sa.Column("decision", sa.String(32), nullable=False),
        sa.Column("note", sa.String(500), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("reviewed_by_user_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "candidate_id"],
            [
                "red_team_evidence_orphan_candidates.org_id",
                "red_team_evidence_orphan_candidates.workspace_id",
                "red_team_evidence_orphan_candidates.id",
            ],
            ondelete="RESTRICT",
            name="fk_red_team_evidence_orphan_review_candidate_scope",
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by_user_id"], ["users.id"],
            ondelete="RESTRICT",
            name="fk_red_team_evidence_orphan_review_actor",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "candidate_id", "idempotency_key",
            name="uq_red_team_evidence_orphan_review_idempotency",
        ),
        sa.CheckConstraint(
            "decision IN ('confirmed_orphan','retain','not_orphan','needs_investigation')",
            name="ck_red_team_evidence_orphan_review_decision",
        ),
        sa.CheckConstraint(
            "length(idempotency_key) BETWEEN 1 AND 128",
            name="ck_red_team_evidence_orphan_review_idempotency",
        ),
    )
    op.create_index(
        "ix_red_team_evidence_orphan_review_candidate_created",
        "red_team_evidence_orphan_reviews",
        ["org_id", "workspace_id", "candidate_id", "created_at"],
    )

    if op.get_bind().dialect.name == "postgresql":
        predicate = """agency_os_private.user_has_workspace_access(
            org_id, workspace_id,
            nullif(current_setting('agency_os.user_id', true), '')
        )"""
        op.execute("ALTER TABLE public.red_team_evidence_orphan_reviews ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE public.red_team_evidence_orphan_reviews FORCE ROW LEVEL SECURITY")
        op.execute(
            "CREATE POLICY tenant_isolation ON public.red_team_evidence_orphan_reviews "
            f"USING ({predicate}) WITH CHECK ({predicate} AND reviewed_by_user_id = "
            "nullif(current_setting('agency_os.user_id', true), ''))"
        )
        op.execute(
            "REVOKE ALL ON TABLE public.red_team_evidence_orphan_reviews "
            "FROM PUBLIC, agency_os_worker"
        )
        op.execute(
            "GRANT SELECT, INSERT ON TABLE public.red_team_evidence_orphan_reviews TO agency_os_app"
        )
        op.execute(
            "REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.red_team_evidence_orphan_reviews "
            "FROM agency_os_app"
        )
        op.execute("""
            CREATE OR REPLACE FUNCTION agency_os_private.reject_red_team_orphan_review_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            SET search_path = pg_catalog
            AS $$
            BEGIN
                RAISE EXCEPTION 'Red Team orphan review records are append-only';
            END;
            $$
        """)
        op.execute("""
            REVOKE ALL ON FUNCTION
            agency_os_private.reject_red_team_orphan_review_mutation() FROM PUBLIC
        """)
        op.execute("""
            CREATE TRIGGER red_team_evidence_orphan_reviews_append_only
            BEFORE UPDATE OR DELETE ON public.red_team_evidence_orphan_reviews
            FOR EACH ROW EXECUTE FUNCTION
            agency_os_private.reject_red_team_orphan_review_mutation()
        """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: founder orphan-review records are immutable governance evidence."
    )
