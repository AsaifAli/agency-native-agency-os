"""Persist non-destructive, workspace-scoped exact-version orphan candidates."""
from alembic import op
import sqlalchemy as sa


revision = "p6q8r0t2v4x6"
down_revision = "d4f6a8c0e2b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "red_team_evidence_orphan_candidates",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("artifact_id", sa.String(36), nullable=False),
        sa.Column("object_version_token", sa.String(256), nullable=False),
        sa.Column("is_delete_marker", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("status", sa.String(24), nullable=False, server_default="discovered"),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("observation_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_note", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"],
            ondelete="RESTRICT", name="fk_red_team_evidence_orphan_workspace_scope",
        ),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "artifact_id", "object_version_token",
            name="uq_red_team_evidence_orphan_exact_version",
        ),
        sa.CheckConstraint(
            "status IN ('discovered','manual_review','resolved')",
            name="ck_red_team_evidence_orphan_candidate_status",
        ),
        sa.CheckConstraint(
            "length(artifact_id) = 36",
            name="ck_red_team_evidence_orphan_artifact_id_length",
        ),
        sa.CheckConstraint(
            "length(object_version_token) BETWEEN 1 AND 256",
            name="ck_red_team_evidence_orphan_version_token_length",
        ),
        sa.CheckConstraint(
            "observation_count BETWEEN 1 AND 1000000",
            name="ck_red_team_evidence_orphan_observations",
        ),
    )
    op.create_index(
        "ix_red_team_evidence_orphan_scope_status_seen",
        "red_team_evidence_orphan_candidates",
        ["org_id", "workspace_id", "status", "last_seen_at"],
    )

    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute(
        "ALTER TABLE public.red_team_evidence_orphan_candidates "
        "ENABLE ROW LEVEL SECURITY"
    )
    op.execute(
        "ALTER TABLE public.red_team_evidence_orphan_candidates "
        "FORCE ROW LEVEL SECURITY"
    )
    op.execute("""
        CREATE POLICY tenant_isolation
        ON public.red_team_evidence_orphan_candidates
        USING (agency_os_private.user_has_workspace_access(
            org_id, workspace_id,
            nullif(current_setting('agency_os.user_id', true), '')
        ))
    """)
    # Candidate persistence will be exposed only through capability-checked
    # SECURITY DEFINER RPCs. Neither application nor worker roles receive
    # direct mutation privileges in this migration.
    op.execute("""
        REVOKE ALL ON TABLE public.red_team_evidence_orphan_candidates
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        GRANT SELECT ON TABLE public.red_team_evidence_orphan_candidates
        TO agency_os_app
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: orphan discovery records are audit and "
        "retention evidence; use a reviewed forward migration."
    )
