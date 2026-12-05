"""Fence deletion request identity, approvals and terminal receipts."""
from alembic import op
import hashlib
import json
import sqlalchemy as sa

revision = "td20261206f6"
down_revision = "td20261206e5"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    # Earlier releases recorded successful local erasures without a digest.
    # Backfill a clearly labelled legacy receipt over evidence still available.
    legacy_rows = bind.execute(sa.text("""
        SELECT id, org_id, workspace_id, target_kind, target_id, approval_id,
               requested_by, policy_version, reason, receipt_ref, completed_at,
               requested_at
          FROM data_deletion_requests
         WHERE status = 'completed' AND receipt_sha256 IS NULL
    """)).mappings().all()
    for row in legacy_rows:
        completed_at = row["completed_at"] or row["requested_at"]
        receipt_ref = row["receipt_ref"] or (
            f"db:legacy:{row['target_kind']}:{row['target_id']}"
        )
        evidence = {
            "request_id": row["id"], "org_id": row["org_id"],
            "workspace_id": row["workspace_id"], "target_kind": row["target_kind"],
            "target_id": row["target_id"], "approval_id": row["approval_id"],
            "requested_by": row["requested_by"],
            "reason_sha256": hashlib.sha256(row["reason"].encode("utf-8")).hexdigest(),
            "policy_version": row["policy_version"], "receipt_ref": receipt_ref,
            "effect": "legacy_completion_backfill",
            "completed_at": completed_at.isoformat(),
        }
        canonical = json.dumps(
            evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8")
        bind.execute(
            sa.text("""
                UPDATE data_deletion_requests
                   SET receipt_ref = :receipt_ref,
                       completed_at = :completed_at,
                       receipt_sha256 = :receipt_sha256
                 WHERE id = :request_id
            """),
            {
                "receipt_ref": receipt_ref, "completed_at": completed_at,
                "receipt_sha256": hashlib.sha256(canonical).hexdigest(),
                "request_id": row["id"],
            },
        )
    op.create_check_constraint(
        "ck_deletion_request_completed_receipt",
        "data_deletion_requests",
        "status != 'completed' OR (receipt_ref IS NOT NULL AND receipt_sha256 IS NOT NULL AND completed_at IS NOT NULL)",
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("REVOKE UPDATE ON public.data_deletion_requests FROM agency_os_app")
        op.execute("""
            CREATE OR REPLACE FUNCTION agency_os_private.guard_data_deletion_request()
            RETURNS trigger
            LANGUAGE plpgsql
            SET search_path = pg_catalog, public, agency_os_private
            AS $function$
            BEGIN
                IF session_user = 'agency_os_app' THEN
                    RAISE EXCEPTION 'application role cannot mutate deletion governance records'
                        USING ERRCODE = '42501';
                END IF;

                IF session_user = 'agency_os_worker' AND (
                    NEW.id IS DISTINCT FROM OLD.id
                    OR NEW.org_id IS DISTINCT FROM OLD.org_id
                    OR NEW.workspace_id IS DISTINCT FROM OLD.workspace_id
                    OR NEW.target_kind IS DISTINCT FROM OLD.target_kind
                    OR NEW.target_id IS DISTINCT FROM OLD.target_id
                    OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
                    OR NEW.reason IS DISTINCT FROM OLD.reason
                    OR NEW.policy_version IS DISTINCT FROM OLD.policy_version
                    OR NEW.approval_id IS DISTINCT FROM OLD.approval_id
                    OR NEW.requested_by IS DISTINCT FROM OLD.requested_by
                    OR NEW.requested_at IS DISTINCT FROM OLD.requested_at
                    OR NEW.created_at IS DISTINCT FROM OLD.created_at
                ) THEN
                    RAISE EXCEPTION 'deletion request identity and approval binding are immutable'
                        USING ERRCODE = '42501';
                END IF;

                IF OLD.receipt_ref IS NOT NULL AND NEW.receipt_ref IS DISTINCT FROM OLD.receipt_ref THEN
                    RAISE EXCEPTION 'deletion receipt reference is immutable'
                        USING ERRCODE = '42501';
                END IF;
                IF OLD.receipt_sha256 IS NOT NULL AND NEW.receipt_sha256 IS DISTINCT FROM OLD.receipt_sha256 THEN
                    RAISE EXCEPTION 'deletion receipt digest is immutable'
                        USING ERRCODE = '42501';
                END IF;
                IF OLD.completed_at IS NOT NULL AND NEW.completed_at IS DISTINCT FROM OLD.completed_at THEN
                    RAISE EXCEPTION 'deletion completion timestamp is immutable'
                        USING ERRCODE = '42501';
                END IF;
                IF OLD.status IN ('completed', 'manual_review') AND NEW.status IS DISTINCT FROM OLD.status THEN
                    RAISE EXCEPTION 'terminal deletion request state is immutable'
                        USING ERRCODE = '23514';
                END IF;
                RETURN NEW;
            END
            $function$
        """)
        op.execute("""
            ALTER FUNCTION agency_os_private.guard_data_deletion_request()
            OWNER TO agency_os_migrator
        """)
        op.execute("""
            REVOKE ALL ON FUNCTION agency_os_private.guard_data_deletion_request()
            FROM PUBLIC, agency_os_app
        """)
        op.execute("""
            GRANT EXECUTE ON FUNCTION agency_os_private.guard_data_deletion_request()
            TO agency_os_worker
        """)
        op.execute("""
            CREATE TRIGGER trg_data_deletion_request_guard
            BEFORE UPDATE ON public.data_deletion_requests
            FOR EACH ROW EXECUTE FUNCTION agency_os_private.guard_data_deletion_request()
        """)


def downgrade():
    raise RuntimeError("Unsafe downgrade refused: deletion approvals and receipts are durable governance evidence.")
