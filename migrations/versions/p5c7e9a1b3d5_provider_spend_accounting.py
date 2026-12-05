"""Create tenant-scoped Claude provider spend policy and accounting tables.

Amounts are integer USD cents. This migration creates accounting evidence and
projections only; it does not enable a monthly cap or perform provider calls.
"""
from alembic import op
import sqlalchemy as sa


revision = "p5c7e9a1b3d5"
down_revision = "q5c3d7e9a1b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()

    # The spend ledger references usage evidence using a tenant-scoped FK.
    with op.batch_alter_table("provider_usage_observations") as batch:
        batch.create_unique_constraint(
            "uq_provider_usage_observation_scope_id",
            ["org_id", "workspace_id", "id"],
        )

    op.create_table(
        "provider_spend_policies",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("provider", sa.String(80), nullable=False),
        sa.Column("currency", sa.String(3), server_default="USD", nullable=False),
        sa.Column("period_kind", sa.String(32), server_default="calendar_month", nullable=False),
        sa.Column("limit_minor", sa.BigInteger(), nullable=True),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_by", sa.String(36), nullable=False),
        sa.Column("updated_by", sa.String(36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("org_id", "workspace_id", "provider", name="uq_provider_spend_policy_scope_provider"),
        sa.CheckConstraint("currency = 'USD'", name="ck_provider_spend_policy_currency_usd"),
        sa.CheckConstraint("period_kind = 'calendar_month'", name="ck_provider_spend_policy_period_kind"),
        sa.CheckConstraint("limit_minor IS NULL OR limit_minor > 0", name="ck_provider_spend_policy_limit_positive"),
        sa.CheckConstraint("length(provider) BETWEEN 1 AND 80", name="ck_provider_spend_policy_provider_nonempty"),
        sa.CheckConstraint("NOT enabled OR limit_minor IS NOT NULL", name="ck_provider_spend_policy_enabled_requires_limit"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"], ondelete="RESTRICT", name="fk_provider_spend_policy_workspace_scope"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_provider_spend_policy_created_by"),
        sa.ForeignKeyConstraint(["updated_by"], ["users.id"], name="fk_provider_spend_policy_updated_by"),
    )

    op.create_table(
        "provider_spend_accounts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("provider", sa.String(80), nullable=False),
        sa.Column("currency", sa.String(3), server_default="USD", nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reserved_minor", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("settled_minor", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("unknown_minor", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("org_id", "workspace_id", "provider", "period_start", name="uq_provider_spend_account_period"),
        sa.UniqueConstraint("org_id", "workspace_id", "provider", "currency", "period_start", name="uq_provider_spend_account_reservation_fk"),
        sa.CheckConstraint("currency = 'USD'", name="ck_provider_spend_account_currency_usd"),
        sa.CheckConstraint("period_end > period_start", name="ck_provider_spend_account_period_bounds"),
        sa.CheckConstraint("reserved_minor >= 0 AND settled_minor >= 0 AND unknown_minor >= 0", name="ck_provider_spend_account_buckets_nonnegative"),
        sa.CheckConstraint("version >= 1", name="ck_provider_spend_account_version_positive"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"], ondelete="RESTRICT", name="fk_provider_spend_account_workspace_scope"),
    )

    op.create_table(
        "provider_spend_reservations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("execution_id", sa.String(36), nullable=False),
        sa.Column("attempt_id", sa.String(36), nullable=False),
        sa.Column("provider", sa.String(80), nullable=False),
        sa.Column("provider_session_id", sa.String(200), nullable=True),
        sa.Column("currency", sa.String(3), server_default="USD", nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(20), server_default="reserved", nullable=False),
        sa.Column("idempotency_key", sa.String(160), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("org_id", "workspace_id", "provider", "idempotency_key", name="uq_provider_spend_reservation_idempotency"),
        sa.UniqueConstraint("org_id", "workspace_id", "provider", "provider_session_id", name="uq_provider_spend_reservation_provider_session"),
        sa.UniqueConstraint("org_id", "workspace_id", "id", name="uq_provider_spend_reservation_scope_id"),
        sa.CheckConstraint("currency = 'USD'", name="ck_provider_spend_reservation_currency_usd"),
        sa.CheckConstraint("amount_minor > 0", name="ck_provider_spend_reservation_amount_positive"),
        sa.CheckConstraint("status IN ('reserved', 'settled', 'released', 'unknown')", name="ck_provider_spend_reservation_status"),
        sa.CheckConstraint("length(idempotency_key) BETWEEN 1 AND 160", name="ck_provider_spend_reservation_idempotency_nonempty"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"], ondelete="RESTRICT", name="fk_provider_spend_reservation_workspace_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "execution_id"], ["executions.org_id", "executions.workspace_id", "executions.id"], ondelete="RESTRICT", name="fk_provider_spend_reservation_execution_scope"),
        sa.ForeignKeyConstraint(["execution_id", "attempt_id"], ["execution_attempts.execution_id", "execution_attempts.id"], ondelete="RESTRICT", name="fk_provider_spend_reservation_attempt_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "provider", "currency", "period_start"], ["provider_spend_accounts.org_id", "provider_spend_accounts.workspace_id", "provider_spend_accounts.provider", "provider_spend_accounts.currency", "provider_spend_accounts.period_start"], ondelete="RESTRICT", name="fk_provider_spend_reservation_account_period"),
    )

    op.create_table(
        "provider_spend_ledger_entries",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("org_id", sa.String(36), nullable=False),
        sa.Column("workspace_id", sa.String(36), nullable=False),
        sa.Column("reservation_id", sa.String(36), nullable=False),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("observation_id", sa.String(36), nullable=True),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("source", sa.String(40), nullable=False),
        sa.Column("actor_user_id", sa.String(36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("org_id", "workspace_id", "idempotency_key", name="uq_provider_spend_ledger_idempotency"),
        sa.CheckConstraint("event_type IN ('reserved', 'settled', 'released', 'unknown', 'manual_adjustment')", name="ck_provider_spend_ledger_event_type"),
        sa.CheckConstraint("amount_minor >= 0", name="ck_provider_spend_ledger_amount_nonnegative"),
        sa.CheckConstraint("source IN ('worker', 'provider_reconciliation', 'founder_adjustment')", name="ck_provider_spend_ledger_source"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id"], ["workspaces.org_id", "workspaces.id"], ondelete="RESTRICT", name="fk_provider_spend_ledger_workspace_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "reservation_id"], ["provider_spend_reservations.org_id", "provider_spend_reservations.workspace_id", "provider_spend_reservations.id"], ondelete="RESTRICT", name="fk_provider_spend_ledger_reservation_scope"),
        sa.ForeignKeyConstraint(["org_id", "workspace_id", "observation_id"], ["provider_usage_observations.org_id", "provider_usage_observations.workspace_id", "provider_usage_observations.id"], ondelete="RESTRICT", name="fk_provider_spend_ledger_observation_scope"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], name="fk_provider_spend_ledger_actor_user"),
    )

    if bind.dialect.name != "postgresql":
        return

    tables = (
        "provider_spend_policies",
        "provider_spend_accounts",
        "provider_spend_reservations",
        "provider_spend_ledger_entries",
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
    for table in tables:
        op.execute(f"ALTER TABLE public.{table} OWNER TO agency_os_migrator")
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON public.{table} "
            f"USING ({predicate}) WITH CHECK ({predicate})"
        )

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.reject_provider_spend_ledger_mutation()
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

            RAISE EXCEPTION 'provider spend ledger entries are append-only'
                USING ERRCODE = '55000';
        END
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.reject_provider_spend_ledger_mutation()
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION agency_os_private.reject_provider_spend_ledger_mutation()
        FROM PUBLIC
    """)
    op.execute("""
        CREATE TRIGGER provider_spend_ledger_append_only
        BEFORE UPDATE OR DELETE ON public.provider_spend_ledger_entries
        FOR EACH ROW
        EXECUTE FUNCTION agency_os_private.reject_provider_spend_ledger_mutation()
    """)

    for table in tables:
        op.execute(f"GRANT SELECT ON TABLE public.{table} TO agency_os_app")
        op.execute(
            f"REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.{table} "
            "FROM PUBLIC, agency_os_app, agency_os_worker"
        )
    op.execute(
        "GRANT SELECT ON TABLE public.provider_spend_policies TO agency_os_worker"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON TABLE public.provider_spend_accounts "
        "TO agency_os_worker"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON TABLE public.provider_spend_reservations "
        "TO agency_os_worker"
    )
    op.execute(
        "GRANT SELECT, INSERT ON TABLE public.provider_spend_ledger_entries "
        "TO agency_os_worker"
    )


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: dropping provider spend accounting would "
        "destroy financial reservation and settlement evidence"
    )
