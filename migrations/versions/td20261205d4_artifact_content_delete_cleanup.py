"""Erase sanitized extracted content atomically with approved artifact deletion."""
from alembic import op

revision = "td20261205d4"
down_revision = "td20261205c3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("ALTER TABLE public.artifacts DROP CONSTRAINT ck_artifacts_content_inspection_status")
    op.execute("""
        ALTER TABLE public.artifacts
        ADD CONSTRAINT ck_artifacts_content_inspection_status
        CHECK (content_inspection_status IN (
            'pending', 'inspected', 'unsupported', 'blocked', 'failed', 'erased'
        ))
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.guard_artifact_delete_fence()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF session_user = 'agency_os_app' AND (
                    NEW.content_inspection_status IS DISTINCT FROM 'pending'
                    OR NEW.extracted_text IS NOT NULL
                    OR NEW.extracted_text_sha256 IS NOT NULL
                    OR NEW.content_redaction_counts::jsonb IS DISTINCT FROM '{}'::jsonb
                    OR NEW.content_parser IS NOT NULL
                    OR NEW.content_parser_version IS NOT NULL
                    OR NEW.content_inspected_at IS NOT NULL
                ) THEN
                    RAISE EXCEPTION 'artifact content inspection evidence is worker-managed'
                        USING ERRCODE = '42501';
                END IF;
                RETURN NEW;
            END IF;

            IF session_user = 'agency_os_app' AND (
                NEW.content_inspection_status IS DISTINCT FROM OLD.content_inspection_status
                OR NEW.extracted_text IS DISTINCT FROM OLD.extracted_text
                OR NEW.extracted_text_sha256 IS DISTINCT FROM OLD.extracted_text_sha256
                OR NEW.content_redaction_counts::jsonb IS DISTINCT FROM OLD.content_redaction_counts::jsonb
                OR NEW.content_parser IS DISTINCT FROM OLD.content_parser
                OR NEW.content_parser_version IS DISTINCT FROM OLD.content_parser_version
                OR NEW.content_inspected_at IS DISTINCT FROM OLD.content_inspected_at
            ) THEN
                RAISE EXCEPTION 'artifact content inspection evidence is worker-managed'
                    USING ERRCODE = '42501';
            END IF;

            IF NEW.status IN ('deleting', 'deleted') AND NEW.legal_hold IS TRUE THEN
                RAISE EXCEPTION 'artifact legal hold prevents deletion'
                    USING ERRCODE = '23514';
            END IF;

            IF OLD.status = 'deleting' AND NEW.status NOT IN ('deleting', 'deleted') THEN
                RAISE EXCEPTION 'artifact deletion lifecycle cannot be reversed'
                    USING ERRCODE = '23514';
            END IF;

            IF OLD.status = 'deleted' AND NEW.status <> 'deleted' THEN
                RAISE EXCEPTION 'deleted artifact tombstones are immutable'
                    USING ERRCODE = '23514';
            END IF;

            IF OLD.status IN ('deleting', 'deleted') AND (
                NEW.org_id IS DISTINCT FROM OLD.org_id
                OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id
                OR NEW.scope_type IS DISTINCT FROM OLD.scope_type
                OR NEW.scope_id IS DISTINCT FROM OLD.scope_id
                OR NEW.storage_provider IS DISTINCT FROM OLD.storage_provider
                OR NEW.object_key IS DISTINCT FROM OLD.object_key
                OR NEW.byte_size IS DISTINCT FROM OLD.byte_size
                OR NEW.sha256 IS DISTINCT FROM OLD.sha256
                OR NEW.object_version IS DISTINCT FROM OLD.object_version
                OR NEW.legal_hold IS DISTINCT FROM OLD.legal_hold
            ) THEN
                RAISE EXCEPTION 'artifact deletion identity and legal-hold metadata are immutable'
                    USING ERRCODE = '23514';
            END IF;

            RETURN NEW;
        END
        $function$
    """)
    op.execute("""
        ALTER FUNCTION agency_os_private.guard_artifact_delete_fence()
        OWNER TO agency_os_migrator
    """)
    op.execute("""
        REVOKE ALL ON FUNCTION agency_os_private.guard_artifact_delete_fence()
        FROM PUBLIC, agency_os_app, agency_os_worker
    """)
    op.execute("DROP TRIGGER IF EXISTS trg_artifacts_delete_fence ON public.artifacts")
    op.execute("""
        CREATE TRIGGER trg_artifacts_delete_fence
        BEFORE INSERT OR UPDATE ON public.artifacts
        FOR EACH ROW
        EXECUTE FUNCTION agency_os_private.guard_artifact_delete_fence()
    """)

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.complete_artifact_delete_with_content_cleanup(
            p_outbox_event_id text, p_attempt integer, p_object_version text,
            p_sha256 text, p_byte_size bigint, p_org_id text,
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
               OR p_org_id IS NULL OR p_workspace_id IS NULL OR p_artifact_id IS NULL THEN
                RAISE EXCEPTION 'invalid artifact deletion content cleanup request'
                    USING ERRCODE = '22023';
            END IF;

            IF agency_os_private.complete_artifact_delete(
                p_outbox_event_id, p_attempt, p_object_version, p_sha256, p_byte_size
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
                   AND delivery.event_type = 'artifact.delete.requested'
                   AND delivery.status = 'published'
            ) THEN
                RAISE EXCEPTION 'artifact deletion cleanup lost its workspace or event binding'
                    USING ERRCODE = '42501';
            END IF;

            UPDATE public.artifacts
               SET content_inspection_status = 'erased',
                   extracted_text = NULL,
                   extracted_text_sha256 = NULL,
                   content_redaction_counts = '{}'::json,
                   content_parser = 'none',
                   content_parser_version = 'none',
                   content_inspected_at = clock_timestamp(),
                   updated_at = clock_timestamp()
             WHERE id = p_artifact_id
               AND org_id = p_org_id
               AND workspace_id = p_workspace_id
               AND status = 'deleted'
               AND object_version = p_object_version
               AND sha256 = p_sha256
               AND byte_size = p_byte_size;

            GET DIAGNOSTICS updated_count = ROW_COUNT;
            IF updated_count <> 1 THEN
                RAISE EXCEPTION 'artifact extracted content cleanup lost its exact tombstone'
                    USING ERRCODE = '40001';
            END IF;
            RETURN true;
        END
        $function$
    """)
    signature = "text, integer, text, text, bigint, text, text, text"
    op.execute(f"ALTER FUNCTION agency_os_private.complete_artifact_delete_with_content_cleanup({signature}) OWNER TO agency_os_migrator")
    op.execute(f"REVOKE ALL ON FUNCTION agency_os_private.complete_artifact_delete_with_content_cleanup({signature}) FROM PUBLIC, agency_os_app")
    op.execute(f"GRANT EXECUTE ON FUNCTION agency_os_private.complete_artifact_delete_with_content_cleanup({signature}) TO agency_os_worker")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        signature = "text, integer, text, text, bigint, text, text, text"
        op.execute(f"REVOKE ALL ON FUNCTION agency_os_private.complete_artifact_delete_with_content_cleanup({signature}) FROM PUBLIC, agency_os_app, agency_os_worker")
        op.execute(f"DROP FUNCTION agency_os_private.complete_artifact_delete_with_content_cleanup({signature})")
    raise RuntimeError(
        "Unsafe downgrade refused: erased artifact content cannot be reconstructed."
    )
