"""Bind agent sessions to an exact client runtime authorization."""
from alembic import op
import sqlalchemy as sa

revision = "w2d4f6a8b0c1"
down_revision = "w1c3e5a7b9d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("client_runtime_authorizations") as batch:
        batch.create_unique_constraint(
            "uq_client_runtime_auth_client_binding",
            ["org_id", "workspace_id", "id", "client_id"],
        )
    with op.batch_alter_table("agent_sessions") as batch:
        batch.add_column(sa.Column("client_id", sa.String(length=36), nullable=True))
        batch.add_column(sa.Column("client_runtime_authorization_id", sa.String(length=36), nullable=True))
        batch.create_foreign_key(
            "fk_agent_session_client_scope", "clients",
            ["org_id", "workspace_id", "client_id"],
            ["org_id", "workspace_id", "id"], ondelete="RESTRICT",
        )
        batch.create_foreign_key(
            "fk_agent_session_client_authorization_scope", "client_runtime_authorizations",
            ["org_id", "workspace_id", "client_runtime_authorization_id", "client_id"],
            ["org_id", "workspace_id", "id", "client_id"], ondelete="RESTRICT",
        )
        batch.create_check_constraint(
            "ck_agent_session_client_authorization_binding",
            "(client_runtime_authorization_id IS NULL AND client_id IS NULL) OR "
            "(client_runtime_authorization_id IS NOT NULL AND client_id IS NOT NULL AND data_class = 'commercial')",
        )
        batch.create_index(
            "ix_agent_session_client_scope",
            ["org_id", "workspace_id", "client_id", "status"],
        )


def downgrade() -> None:
    raise RuntimeError("Unsafe downgrade refused: client session authorization bindings are security history.")
