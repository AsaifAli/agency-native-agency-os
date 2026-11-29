"""Require auditable evidence for telephony recording consent.

Revision ID: aa2b3c4d5e6f
Revises: z9d4f6a8b0c2
"""
from alembic import op
import sqlalchemy as sa

revision = "aa2b3c4d5e6f"
down_revision = "z9d4f6a8b0c2"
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

    # Preserve historical status values, but require auditable evidence for
    # every new transition to granted. Legacy grants remain readable and are
    # denied transcript ingestion until fresh evidence is recorded.
    op.create_check_constraint(
        "ck_call_recording_consent_status",
        "call_sessions",
        "recording_consent IN ('not_requested','pending','granted','declined','withdrawn')",
    )
    op.create_check_constraint(
        "ck_call_recording_consent_evidence",
        "call_sessions",
        """
        (recording_consent_source IS NULL
         AND recording_consent_evidence_reference IS NULL
         AND recording_consent_recorded_at IS NULL
         AND recording_consent_recorded_by IS NULL)
        OR
        (recording_consent_source IS NOT NULL
         AND recording_consent_evidence_reference IS NOT NULL
         AND recording_consent_recorded_at IS NOT NULL
         AND recording_consent_recorded_by IS NOT NULL)
        """,
    )

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.enforce_call_recording_consent_evidence()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            consent_changed boolean := false;
        BEGIN
            IF NEW.recording_consent = 'granted' THEN
                IF TG_OP = 'INSERT' THEN
                    consent_changed := true;
                ELSE
                    consent_changed :=
                        NEW.recording_consent IS DISTINCT FROM OLD.recording_consent
                        OR NEW.recording_consent_source IS DISTINCT FROM OLD.recording_consent_source
                        OR NEW.recording_consent_evidence_reference IS DISTINCT FROM OLD.recording_consent_evidence_reference
                        OR NEW.recording_consent_recorded_at IS DISTINCT FROM OLD.recording_consent_recorded_at
                        OR NEW.recording_consent_recorded_by IS DISTINCT FROM OLD.recording_consent_recorded_by;
                END IF;

                IF consent_changed AND (
                    NEW.recording_consent_source IS NULL
                    OR length(btrim(NEW.recording_consent_source)) = 0
                    OR NEW.recording_consent_evidence_reference IS NULL
                    OR length(btrim(NEW.recording_consent_evidence_reference)) = 0
                    OR NEW.recording_consent_recorded_at IS NULL
                    OR NEW.recording_consent_recorded_by IS NULL
                ) THEN
                    RAISE EXCEPTION 'auditable recording consent evidence is required'
                        USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NEW;
        END
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.enforce_call_recording_consent_evidence()
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION
            agency_os_private.enforce_call_recording_consent_evidence()
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("""
        CREATE TRIGGER trg_call_recording_consent_evidence
        BEFORE INSERT OR UPDATE ON public.call_sessions
        FOR EACH ROW
        EXECUTE FUNCTION agency_os_private.enforce_call_recording_consent_evidence()
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Unsafe downgrade refused: recording-consent evidence is security-critical; "
        "use a reviewed forward migration."
    )
