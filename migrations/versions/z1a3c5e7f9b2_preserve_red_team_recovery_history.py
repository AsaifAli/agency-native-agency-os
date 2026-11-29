"""Preserve Red Team recovery history after assessment/attempt retention cleanup.

Recovery events are historical execution evidence, not owned child records.
Their tenant and business identifiers intentionally remain as immutable scalar
references after the corresponding assessment or attempt is purged.
"""
from alembic import op
from sqlalchemy import text


revision = "z1a3c5e7f9b2"
down_revision = "c3d5e7a9b1f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    expected_constraints = {
        ("org_id", "workspace_id", "assessment_id"): "public.red_team_assessments",
        ("org_id", "workspace_id", "attempt_id"): "public.red_team_scenario_attempts",
        ("org_id", "workspace_id", "next_attempt_id"): "public.red_team_scenario_attempts",
    }
    bind = op.get_bind()
    constraints = bind.execute(text("""
        SELECT
            constraint_row.conname,
            array_agg(attribute_row.attname ORDER BY key_column.ordinality) AS columns,
            referenced_namespace.nspname || '.' || referenced_table.relname
                AS referenced_table,
            constraint_row.confdeltype
        FROM pg_catalog.pg_constraint AS constraint_row
        JOIN pg_catalog.pg_class AS source_table
          ON source_table.oid = constraint_row.conrelid
        JOIN pg_catalog.pg_namespace AS source_namespace
          ON source_namespace.oid = source_table.relnamespace
        JOIN pg_catalog.pg_class AS referenced_table
          ON referenced_table.oid = constraint_row.confrelid
        JOIN pg_catalog.pg_namespace AS referenced_namespace
          ON referenced_namespace.oid = referenced_table.relnamespace
        JOIN LATERAL unnest(constraint_row.conkey)
            WITH ORDINALITY AS key_column(attnum, ordinality) ON true
        JOIN pg_catalog.pg_attribute AS attribute_row
          ON attribute_row.attrelid = constraint_row.conrelid
         AND attribute_row.attnum = key_column.attnum
        WHERE source_namespace.nspname = 'agency_os_private'
          AND source_table.relname = 'red_team_worker_recovery_events'
          AND constraint_row.contype = 'f'
        GROUP BY
            constraint_row.oid,
            constraint_row.conname,
            referenced_namespace.nspname,
            referenced_table.relname,
            constraint_row.confdeltype
    """)).mappings().all()

    if len(constraints) != len(expected_constraints):
        raise RuntimeError(
            "Unexpected Red Team recovery-history foreign-key inventory; "
            "refusing to alter an unrecognized schema"
        )

    removed = set()
    for constraint in constraints:
        columns = tuple(constraint["columns"])
        expected_target = expected_constraints.get(columns)
        if (
            expected_target is None
            or constraint["referenced_table"] != expected_target
            or constraint["confdeltype"] != "c"
            or columns in removed
        ):
            raise RuntimeError(
                "Unexpected Red Team recovery-history foreign key; "
                "refusing to remove an unrecognized constraint"
            )
        op.drop_constraint(
            constraint["conname"],
            "red_team_worker_recovery_events",
            schema="agency_os_private",
            type_="foreignkey",
        )
        removed.add(columns)

    if removed != set(expected_constraints):
        raise RuntimeError(
            "Red Team recovery-history foreign-key inventory was incomplete"
        )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: restoring cascading foreign keys would allow "
        "business-record retention to erase durable Red Team recovery evidence."
    )
