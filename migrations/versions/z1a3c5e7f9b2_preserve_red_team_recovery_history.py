"""Preserve Red Team recovery history after assessment/attempt retention cleanup.

Recovery events are historical execution evidence, not owned child records.
Their tenant and business identifiers intentionally remain as immutable scalar
references after the corresponding assessment or attempt is purged.
"""
from alembic import op


revision = "z1a3c5e7f9b2"
down_revision = "c3d5e7a9b1f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # The original constraints used ON DELETE CASCADE. That would silently
    # erase recovery evidence when ordinary assessment/attempt retention runs.
    # Keep the UUID/string identifiers as historical references, not FKs.
    for constraint_name in (
        "red_team_worker_recovery_events_org_id_workspace_id_assessment_id_fkey",
        "red_team_worker_recovery_events_org_id_workspace_id_attempt_id_fkey",
        "red_team_worker_recovery_events_org_id_workspace_id_next_attempt_id_fkey",
    ):
        op.drop_constraint(
            constraint_name,
            "red_team_worker_recovery_events",
            schema="agency_os_private",
            type_="foreignkey",
        )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: restoring cascading foreign keys would allow "
        "business-record retention to erase durable Red Team recovery evidence."
    )
