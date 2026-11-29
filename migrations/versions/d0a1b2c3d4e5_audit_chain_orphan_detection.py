"""Retain orphaned audit-chain entries for deletion detection.

The audit event table is append-only for non-superuser roles. The chain ledger
must not cascade with or block deletion of the source row: a privileged delete
must leave evidence that the verifier can report.
"""
from alembic import op


revision = "d0a1b2c3d4e5"
down_revision = "c5e7a9b1d3f5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        ALTER TABLE agency_os_private.audit_event_chain
        DROP CONSTRAINT IF EXISTS audit_event_chain_event_id_fkey
    """)
    op.execute("""
        ALTER TABLE agency_os_private.audit_event_chain
        DROP CONSTRAINT IF EXISTS audit_event_chain_org_id_fkey
    """)
    op.execute("""
        ALTER TABLE agency_os_private.audit_event_chain_heads
        DROP CONSTRAINT IF EXISTS audit_event_chain_heads_org_id_fkey
    """)
    op.execute("""
        COMMENT ON COLUMN agency_os_private.audit_event_chain.event_id IS
        'Intentionally has no FK to audit_events: retain this chain entry if a privileged actor deletes the source event so verification can detect the deletion.'
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    raise RuntimeError(
        "Unsafe downgrade refused: restoring cascading referential coupling "
        "would erase or prevent preservation of audit deletion evidence"
    )
