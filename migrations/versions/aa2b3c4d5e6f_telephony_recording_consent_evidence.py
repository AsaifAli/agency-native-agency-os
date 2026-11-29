"""Require auditable evidence for telephony recording consent.

Revision ID: aa2b3c4d5e6f
Revises: z9d4f6a8b0c2
"""
from alembic import op
import sqlalchemy as sa

revision = "aa2b3c4d5e6f"
down_revision = "a0b1c2d3e4f5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("call_sessions", sa.Column("recording_consent_source", sa.String(length=24), nullable=True))
    op.add_column(
        "call_sessions",
        sa.Column("recording_consent_evidence_reference", sa.String(length=512), nullable=True),
    )
    op.add_column(
        "call_sessions",
        sa.Column("recording_consent_recorded_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "call_sessions",
        sa.Column("recording_consent_recorded_by", sa.String(length=36), nullable=True),
    )
    op.create_foreign_key(
        "fk_call_recording_consent_recorded_by_users",
        "call_sessions",
        "users",
        ["recording_consent_recorded_by"],
        ["id"],
    )

    # Previous API callers could self-assert consent without evidence. Fail closed
    # for historical records rather than treating those assertions as proof.
    op.execute(
        """
        UPDATE call_sessions
        SET recording_consent = 'not_requested',
            recording_consent_source = NULL,
            recording_consent_evidence_reference = NULL,
            recording_consent_recorded_at = NULL,
            recording_consent_recorded_by = NULL
        WHERE recording_consent = 'granted'
        """
    )
    op.create_check_constraint(
        "ck_call_recording_consent_status",
        "call_sessions",
        "recording_consent IN ('not_requested','pending','granted','declined','withdrawn')",
    )
    op.create_check_constraint(
        "ck_call_recording_consent_evidence",
        "call_sessions",
        """
        (recording_consent IN ('not_requested','pending')
         AND recording_consent_source IS NULL
         AND recording_consent_evidence_reference IS NULL
         AND recording_consent_recorded_at IS NULL
         AND recording_consent_recorded_by IS NULL)
        OR
        (recording_consent = 'declined'
         AND (
             (recording_consent_source IS NULL
              AND recording_consent_evidence_reference IS NULL
              AND recording_consent_recorded_at IS NULL
              AND recording_consent_recorded_by IS NULL)
             OR
             (recording_consent_source IS NOT NULL
              AND recording_consent_evidence_reference IS NOT NULL
              AND recording_consent_recorded_at IS NOT NULL
              AND recording_consent_recorded_by IS NOT NULL)
         ))
        OR
        (recording_consent IN ('granted','withdrawn')
         AND recording_consent_source IS NOT NULL
         AND recording_consent_evidence_reference IS NOT NULL
         AND recording_consent_recorded_at IS NOT NULL
         AND recording_consent_recorded_by IS NOT NULL)
        """,
    )


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: recording-consent evidence is security-critical; "
        "use a reviewed forward migration."
    )
