"""Bind tool invocations to the identity that owns their session.

Revision ID: c9e2a4b6d810
Revises: ab2c3d4e5f67
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "c9e2a4b6d810"
down_revision: Union[str, Sequence[str], None] = "ab2c3d4e5f67"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    invalid_count = op.get_bind().execute(sa.text("""
        SELECT count(*)
        FROM public.tool_invocations AS ti
        LEFT JOIN public.agent_sessions AS s
          ON s.org_id = ti.org_id
         AND s.workspace_id = ti.workspace_id
         AND s.machine_identity_id = ti.machine_identity_id
         AND s.id = ti.session_id
        WHERE s.id IS NULL
    """)).scalar_one()
    if invalid_count:
        raise RuntimeError(
            "Refusing to add tool invocation identity/session integrity "
            f"constraint: {invalid_count} existing row(s) reference a session "
            "owned by a different identity or scope. Reconcile these rows "
            "under an audited maintenance procedure before retrying."
        )

    # PostgreSQL requires a unique key matching the full referenced
    # identity/session tuple. The session id is already globally unique, but
    # the composite key makes the ownership relationship explicit.
    op.create_unique_constraint(
        "uq_agent_session_identity_scope_id",
        "agent_sessions",
        ["org_id", "workspace_id", "machine_identity_id", "id"],
    )
    op.drop_constraint(
        "fk_tool_invocation_session_scope",
        "tool_invocations",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_tool_invocation_identity_session_scope",
        "tool_invocations",
        "agent_sessions",
        ["org_id", "workspace_id", "machine_identity_id", "session_id"],
        ["org_id", "workspace_id", "machine_identity_id", "id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: removing the identity/session foreign key "
        "would weaken tool invocation referential integrity."
    )
