"""Add an append-only, workspace-scoped provider usage observation ledger.

Provider snapshots remain cumulative and idempotent per execution attempt. This
ledger is evidence storage, not a workspace budget or a currency conversion
layer. Reservation and settlement policy is intentionally a separate milestone.
"""
from alembic import op
import sqlalchemy as sa


revision = "a1c9e7b5d3f2"
down_revision = "z6f1b3d8a2c5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()

    with op.batch_alter_table("executions") as batch:
        batch.create_unique_constraint(
            "uq_execution_scope_id", ["org_id", "workspace_id", "id"]
        )
    with op.batch_alter_table("execution_attempts") as batch:
        batch.create_unique_constraint(
            "uq_execution_attempt_execution_id", ["execution_id", "id"]
        )

    op.create_table(
        "provider_usage_observations",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("org_id", sa.String(length=36), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.Column("execution_id", sa.String(length=36), nullable=False),
        sa.Column("attempt_id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=80), nullable=False),
        sa.Column("provider_session_id", sa.String(length=200), nullable=True),
        sa.Column("source", sa.String(length=80), nullable=False),
        sa.Column("snapshot_sha256", sa.String(length=64), nullable=False),
        sa.Column("usage", sa.JSON(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "org_id", "workspace_id", "attempt_id", "snapshot_sha256",
            name="uq_provider_usage_observation_snapshot",
        ),
        sa.CheckConstraint(
            "length(snapshot_sha256) = 64",
            name="ck_provider_usage_snapshot_sha256_length",
        ),
        sa.CheckConstraint(
            "length(provider) BETWEEN 1 AND 80",
            name="ck_provider_usage_provider_nonempty",
        ),
        sa.CheckConstraint(
            "source IN ('runtime_result', 'failure_result', 'provider_session_reconciliation')",
            name="ck_provider_usage_source",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id"],
            ["workspaces.org_id", "workspaces.id"],
            ondelete="RESTRICT",
            name="fk_provider_usage_observation_workspace_scope",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "workspace_id", "execution_id"],
            ["executions.org_id", "executions.workspace_id", "executions.id"],
            ondelete="RESTRICT",
            name="fk_provider_usage_observation_execution_scope",
        ),
        sa.ForeignKeyConstraint(
            ["execution_id", "attempt_id"],
            ["execution_attempts.execution_id", "execution_attempts.id"],
            ondelete="RESTRICT",
            name="fk_provider_usage_observation_attempt_execution",
        ),
    )
    op.create_index(
        "ix_provider_usage_observations_workspace_observed",
        "provider_usage_observations",
        ["org_id", "workspace_id", "observed_at"],
    )
    op.create_index(
        "ix_provider_usage_observations_execution_observed",
        "provider_usage_observations",
        ["execution_id", "observed_at"],
    )

    if bind.dialect.name != "postgresql":
        return

    op.execute(
        "ALTER TABLE public.provider_usage_observations OWNER TO agency_os_migrator"
    )
    op.execute(
        "ALTER TABLE public.provider_usage_observations ENABLE ROW LEVEL SECURITY"
    )
    op.execute(
        "ALTER TABLE public.provider_usage_observations FORCE ROW LEVEL SECURITY"
    )
    predicate = """
        (
            agency_os_private.user_has_workspace_access(
                org_id, workspace_id,
                nullif(current_setting('agency_os.user_id', true), '')
            )
            OR (
                session_user <> 'agency_os_worker'
                AND org_id = nullif(current_setting('agency_os.machine_org_id', true), '')
                AND workspace_id = nullif(current_setting('agency_os.machine_workspace_id', true), '')
            )
            OR (
                session_user = 'agency_os_worker'
                AND (
                    agency_os_private.worker_has_execution_context(org_id, workspace_id, NULL)
                    OR agency_os_private.worker_has_workspace_context(org_id, workspace_id)
                )
            )
        )
    """
    op.execute(
        "CREATE POLICY tenant_isolation ON public.provider_usage_observations "
        f"USING ({predicate}) WITH CHECK ({predicate})"
    )
    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.reject_provider_usage_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE caller_is_superuser boolean;
        BEGIN
            SELECT r.rolsuper INTO caller_is_superuser
            FROM pg_catalog.pg_roles AS r
            WHERE r.rolname = session_user;

            IF coalesce(caller_is_superuser, false) THEN
                IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
                RETURN NEW;
            END IF;

            RAISE EXCEPTION 'provider usage observations are append-only'
                USING ERRCODE = '55000';
        END
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.reject_provider_usage_mutation()
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION agency_os_private.reject_provider_usage_mutation()
        FROM PUBLIC
    """)
    op.execute("""
        CREATE TRIGGER provider_usage_observations_append_only
        BEFORE UPDATE OR DELETE ON public.provider_usage_observations
        FOR EACH ROW
        EXECUTE FUNCTION agency_os_private.reject_provider_usage_mutation()
    """)
    op.execute("""
        GRANT SELECT ON TABLE public.provider_usage_observations
        TO agency_os_app
    """)
    op.execute("""
        GRANT SELECT, INSERT ON TABLE public.provider_usage_observations
        TO agency_os_worker
    """)
    op.execute("""
        REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.provider_usage_observations
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: dropping provider usage observations would "
        "destroy append-only billing evidence"
    )
