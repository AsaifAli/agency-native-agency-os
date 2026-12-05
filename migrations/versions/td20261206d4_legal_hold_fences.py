"""Add immutable legal-hold flags to erasable session and invocation payloads."""
from alembic import op
import sqlalchemy as sa

revision = "td20261206d4"
down_revision = "td20261206c3"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("agent_sessions", sa.Column("legal_hold", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("tool_invocations", sa.Column("legal_hold", sa.Boolean(), nullable=False, server_default=sa.false()))
    if op.get_bind().dialect.name == "postgresql":
        for table in ("agent_sessions", "tool_invocations"):
            function_name = f"guard_{table}_legal_hold"
            op.execute(f"""
                CREATE OR REPLACE FUNCTION agency_os_private.{function_name}()
                RETURNS trigger LANGUAGE plpgsql
                SET search_path = pg_catalog, public, agency_os_private
                AS $function$
                BEGIN
                    IF session_user IN ('agency_os_app', 'agency_os_worker') AND (
                        (TG_OP = 'INSERT' AND NEW.legal_hold IS TRUE)
                        OR (TG_OP = 'UPDATE' AND NEW.legal_hold IS DISTINCT FROM OLD.legal_hold)
                    ) THEN
                        RAISE EXCEPTION 'legal hold is controlled by trusted governance operations'
                            USING ERRCODE = '42501';
                    END IF;
                    RETURN NEW;
                END
                $function$
            """)
            op.execute(f"ALTER FUNCTION agency_os_private.{function_name}() OWNER TO agency_os_migrator")
            op.execute(f"REVOKE ALL ON FUNCTION agency_os_private.{function_name}() FROM PUBLIC, agency_os_app, agency_os_worker")
            op.execute(f"CREATE TRIGGER trg_{table}_legal_hold BEFORE INSERT OR UPDATE ON public.{table} FOR EACH ROW EXECUTE FUNCTION agency_os_private.{function_name}()")


def downgrade():
    raise RuntimeError("Unsafe downgrade refused: legal-hold controls must remain in force.")
