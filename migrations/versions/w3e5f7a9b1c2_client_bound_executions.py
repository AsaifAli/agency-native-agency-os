"""Bind commercial executions to their client authorization."""
from alembic import op
import sqlalchemy as sa

revision = "w3e5f7a9b1c2"
down_revision = "w2d4f6a8b0c1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("executions") as batch:
        batch.add_column(sa.Column("client_id", sa.String(length=36), nullable=True))
        batch.add_column(sa.Column("client_runtime_authorization_id", sa.String(length=36), nullable=True))
        batch.create_foreign_key(
            "fk_execution_client_scope", "clients",
            ["org_id", "workspace_id", "client_id"],
            ["org_id", "workspace_id", "id"], ondelete="RESTRICT",
        )
        batch.create_foreign_key(
            "fk_execution_client_authorization_scope", "client_runtime_authorizations",
            ["org_id", "workspace_id", "client_runtime_authorization_id", "client_id"],
            ["org_id", "workspace_id", "id", "client_id"], ondelete="RESTRICT",
        )
        batch.create_check_constraint(
            "ck_execution_client_authorization_binding",
            "(client_runtime_authorization_id IS NULL AND client_id IS NULL) OR "
            "(client_runtime_authorization_id IS NOT NULL AND client_id IS NOT NULL AND data_class = 'commercial')",
        )
        batch.create_index(
            "ix_execution_client_authorization",
            ["org_id", "workspace_id", "client_id", "client_runtime_authorization_id"],
        )


def downgrade() -> None:
    raise RuntimeError("Unsafe downgrade refused: execution client authorization bindings are security history.")
