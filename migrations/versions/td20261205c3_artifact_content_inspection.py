"""Persist bounded, sanitized text inspection evidence with artifact scan completion."""
from alembic import op
import sqlalchemy as sa

revision = "td20261205c3"
down_revision = "td20261205b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("artifacts", sa.Column("content_inspection_status", sa.String(20), nullable=False, server_default="pending"))
    op.add_column("artifacts", sa.Column("extracted_text", sa.Text(), nullable=True))
    op.add_column("artifacts", sa.Column("extracted_text_sha256", sa.String(64), nullable=True))
    op.add_column("artifacts", sa.Column("content_redaction_counts", sa.JSON(), nullable=False, server_default=sa.text("'{}'")))
    op.add_column("artifacts", sa.Column("content_parser", sa.String(100), nullable=True))
    op.add_column("artifacts", sa.Column("content_parser_version", sa.String(100), nullable=True))
    op.add_column("artifacts", sa.Column("content_inspected_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint("ck_artifacts_content_inspection_status", "artifacts", "content_inspection_status IN ('pending', 'inspected', 'unsupported', 'blocked', 'failed')")
    op.create_check_constraint("ck_artifacts_extracted_text_size", "artifacts", "extracted_text IS NULL OR length(extracted_text) <= 200000")
    op.create_check_constraint("ck_artifacts_inspection_evidence", "artifacts", "content_inspection_status != 'inspected' OR (extracted_text IS NOT NULL AND extracted_text_sha256 IS NOT NULL AND content_parser IS NOT NULL AND content_parser_version IS NOT NULL AND content_inspected_at IS NOT NULL)")
    op.create_check_constraint("ck_artifacts_uninspected_content_empty", "artifacts", "content_inspection_status = 'inspected' OR (extracted_text IS NULL AND extracted_text_sha256 IS NULL)")

    if op.get_bind().dialect.name == "postgresql":
        op.execute("""
            CREATE OR REPLACE FUNCTION agency_os_private.complete_artifact_scan_with_inspection(
                p_outbox_event_id text, p_attempt integer, p_scan_status text,
                p_scanner_name text, p_scanner_version text, p_object_version text,
                p_sha256 text, p_byte_size bigint, p_content_status text,
                p_extracted_text text, p_extracted_sha256 text, p_redaction_counts jsonb,
                p_parser_name text, p_parser_version text, p_org_id text,
                p_workspace_id text, p_artifact_id text
            )
            RETURNS boolean
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog, public, agency_os_private
            AS $function$
            DECLARE updated_count integer;
            BEGIN
                IF session_user <> 'agency_os_worker'
                   OR p_content_status IS NULL
                   OR p_content_status NOT IN ('inspected', 'unsupported', 'blocked', 'failed')
                   OR p_redaction_counts IS NULL
                   OR jsonb_typeof(p_redaction_counts) <> 'object'
                   OR octet_length(p_redaction_counts::text) > 8192
                   OR EXISTS (
                       SELECT 1 FROM jsonb_each_text(p_redaction_counts) AS item(key, value)
                        WHERE item.key NOT IN ('EMAIL', 'PHONE', 'GOVERNMENT_ID', 'PAYMENT_CARD', 'IBAN')
                           OR item.value !~ '^(0|[1-9][0-9]{0,6})$'
                   )
                   OR p_parser_name IS NULL OR length(btrim(p_parser_name)) NOT BETWEEN 1 AND 100
                   OR p_parser_name ~ '[[:cntrl:]]'
                   OR p_parser_version IS NULL OR length(btrim(p_parser_version)) NOT BETWEEN 1 AND 100
                   OR p_parser_version ~ '[[:cntrl:]]'
                   OR p_org_id IS NULL OR p_workspace_id IS NULL OR p_artifact_id IS NULL
                   OR (p_content_status = 'inspected' AND (
                       p_extracted_text IS NULL OR length(p_extracted_text) NOT BETWEEN 1 AND 200000
                       OR p_extracted_sha256 IS NULL OR p_extracted_sha256 !~ '^[a-f0-9]{64}$'
                   ))
                   OR (p_content_status <> 'inspected' AND (
                       p_extracted_text IS NOT NULL OR p_extracted_sha256 IS NOT NULL
                   ))
                   OR (p_scan_status = 'infected' AND p_content_status <> 'blocked') THEN
                    RAISE EXCEPTION 'invalid artifact content inspection evidence'
                        USING ERRCODE = '22023';
                END IF;

                IF agency_os_private.complete_artifact_scan(
                    p_outbox_event_id, p_attempt, p_scan_status, p_scanner_name,
                    p_scanner_version, p_object_version, p_sha256, p_byte_size
                ) IS DISTINCT FROM true THEN
                    RETURN false;
                END IF;

                IF NOT EXISTS (
                    SELECT 1 FROM agency_os_private.worker_workspace_transaction_context AS ctx
                     WHERE ctx.backend_pid = pg_backend_pid()
                       AND ctx.transaction_id = txid_current()
                       AND ctx.org_id = p_org_id
                       AND ctx.workspace_id = p_workspace_id
                       AND agency_os_private.worker_has_workspace_context(p_org_id, p_workspace_id)
                ) OR NOT EXISTS (
                    SELECT 1 FROM public.outbox_events AS delivery
                     WHERE delivery.id = p_outbox_event_id
                       AND delivery.org_id = p_org_id
                       AND delivery.workspace_id = p_workspace_id
                       AND delivery.aggregate_type = 'artifact'
                       AND delivery.aggregate_id = p_artifact_id
                       AND delivery.event_type = 'artifact.scan.requested'
                       AND delivery.status = 'published'
                ) THEN
                    RAISE EXCEPTION 'artifact content inspection lost its workspace or event binding'
                        USING ERRCODE = '42501';
                END IF;

                UPDATE public.artifacts
                   SET content_inspection_status = p_content_status,
                       extracted_text = p_extracted_text,
                       extracted_text_sha256 = p_extracted_sha256,
                       content_redaction_counts = p_redaction_counts::json,
                       content_parser = btrim(p_parser_name),
                       content_parser_version = btrim(p_parser_version),
                       content_inspected_at = clock_timestamp(),
                       updated_at = clock_timestamp()
                 WHERE id = p_artifact_id AND org_id = p_org_id
                   AND workspace_id = p_workspace_id
                   AND object_version = p_object_version AND sha256 = p_sha256
                   AND byte_size = p_byte_size
                   AND status = CASE WHEN p_scan_status = 'clean' THEN 'available' ELSE 'rejected' END;

                GET DIAGNOSTICS updated_count = ROW_COUNT;
                IF updated_count <> 1 THEN
                    RAISE EXCEPTION 'artifact content inspection lost its exact artifact version'
                        USING ERRCODE = '40001';
                END IF;
                RETURN true;
            END
            $function$
        """)
        signature = "text, integer, text, text, text, text, text, bigint, text, text, text, jsonb, text, text, text, text, text"
        op.execute(f"ALTER FUNCTION agency_os_private.complete_artifact_scan_with_inspection({signature}) OWNER TO agency_os_migrator")
        op.execute(f"REVOKE ALL ON FUNCTION agency_os_private.complete_artifact_scan_with_inspection({signature}) FROM PUBLIC, agency_os_app")
        op.execute(f"GRANT EXECUTE ON FUNCTION agency_os_private.complete_artifact_scan_with_inspection({signature}) TO agency_os_worker")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        signature = "text, integer, text, text, text, text, text, bigint, text, text, text, jsonb, text, text, text, text, text"
        op.execute(f"REVOKE ALL ON FUNCTION agency_os_private.complete_artifact_scan_with_inspection({signature}) FROM PUBLIC, agency_os_app, agency_os_worker")
        op.execute(f"DROP FUNCTION agency_os_private.complete_artifact_scan_with_inspection({signature})")
    op.drop_constraint("ck_artifacts_uninspected_content_empty", "artifacts", type_="check")
    op.drop_constraint("ck_artifacts_inspection_evidence", "artifacts", type_="check")
    op.drop_constraint("ck_artifacts_extracted_text_size", "artifacts", type_="check")
    op.drop_constraint("ck_artifacts_content_inspection_status", "artifacts", type_="check")
    op.drop_column("artifacts", "content_inspected_at")
    op.drop_column("artifacts", "content_parser_version")
    op.drop_column("artifacts", "content_parser")
    op.drop_column("artifacts", "content_redaction_counts")
    op.drop_column("artifacts", "extracted_text_sha256")
    op.drop_column("artifacts", "extracted_text")
    op.drop_column("artifacts", "content_inspection_status")
