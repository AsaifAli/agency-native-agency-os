"""Add recoverable, workspace-scoped Anthropic Vault credential cleanup."""
from alembic import op
import sqlalchemy as sa

revision = "b2e6f8a0c4d1"
down_revision = "aa1c3e5f7b9d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("machine_session_credentials", sa.Column(
        "provider_cleanup_attempts", sa.Integer(), nullable=False, server_default="0",
    ))
    op.add_column("machine_session_credentials", sa.Column(
        "provider_cleanup_next_attempt_at", sa.DateTime(timezone=True),
        nullable=False, server_default=sa.func.now(),
    ))
    op.add_column("machine_session_credentials", sa.Column(
        "provider_cleanup_lease_owner", sa.String(160), nullable=True,
    ))
    op.add_column("machine_session_credentials", sa.Column(
        "provider_cleanup_lease_expires_at", sa.DateTime(timezone=True), nullable=True,
    ))
    op.add_column("machine_session_credentials", sa.Column(
        "provider_cleanup_last_error_code", sa.String(80), nullable=True,
    ))
    op.add_column("machine_session_credentials", sa.Column(
        "provider_cleanup_manual_review_at", sa.DateTime(timezone=True), nullable=True,
    ))
    op.add_column("machine_session_credentials", sa.Column(
        "provider_cleanup_completed_at", sa.DateTime(timezone=True), nullable=True,
    ))
    op.create_check_constraint(
        "ck_mcp_provider_cleanup_attempts",
        "machine_session_credentials",
        "provider_cleanup_attempts >= 0",
    )
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("\n        CREATE INDEX ix_mcp_provider_cleanup_due\n        ON public.machine_session_credentials\n            (org_id, workspace_id, provider_cleanup_next_attempt_at, created_at)\n        WHERE provider_credential_status = 'delete_pending'\n          AND provider_credential_id IS NOT NULL\n          AND provider_cleanup_manual_review_at IS NULL\n    ")
    op.execute("\n        CREATE OR REPLACE FUNCTION agency_os_private.claim_mcp_vault_cleanup(\n            p_worker_id text, p_limit integer DEFAULT 1, p_lease_seconds integer DEFAULT 300\n        )\n        RETURNS TABLE(credential_id text, vault_id text, provider_credential_id text)\n        LANGUAGE plpgsql VOLATILE SECURITY DEFINER\n        SET search_path = pg_catalog, public, agency_os_private\n        AS $function$\n        DECLARE v_org text; v_workspace text;\n        BEGIN\n            SELECT ctx.org_id, ctx.workspace_id INTO v_org, v_workspace\n            FROM agency_os_private.worker_workspace_transaction_context AS ctx\n            JOIN agency_os_private.worker_workspace_capabilities AS cap\n              ON cap.id = ctx.capability_id\n            WHERE ctx.backend_pid = pg_backend_pid()\n              AND ctx.transaction_id = txid_current()\n              AND ctx.worker_id = p_worker_id\n              AND cap.invalidated_at IS NULL\n              AND cap.expires_at > clock_timestamp();\n            IF session_user <> 'agency_os_worker'\n               OR p_worker_id IS NULL OR length(p_worker_id) NOT BETWEEN 1 AND 160\n               OR p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 10\n               OR p_lease_seconds IS NULL OR p_lease_seconds NOT BETWEEN 15 AND 300\n               OR v_org IS NULL OR v_workspace IS NULL\n               OR NOT agency_os_private.worker_has_workspace_context(v_org, v_workspace) THEN\n                RAISE EXCEPTION 'invalid or unauthorized Vault cleanup claim'\n                    USING ERRCODE = '42501';\n            END IF;\n\n            -- A worker crash on its final permitted attempt must become visible\n            -- for manual review after the abandoned lease expires.\n            UPDATE public.machine_session_credentials AS cred\n               SET provider_cleanup_manual_review_at = clock_timestamp(),\n                   provider_cleanup_last_error_code = 'CLEANUP_ATTEMPTS_EXHAUSTED',\n                   provider_cleanup_lease_owner = NULL,\n                   provider_cleanup_lease_expires_at = NULL\n             WHERE cred.org_id = v_org AND cred.workspace_id = v_workspace\n               AND cred.provider_credential_status = 'delete_pending'\n               AND cred.provider_cleanup_attempts >= 8\n               AND cred.provider_cleanup_manual_review_at IS NULL\n               AND cred.provider_cleanup_lease_expires_at <= clock_timestamp();\n\n            RETURN QUERY\n            WITH candidates AS (\n                SELECT cred.id\n                FROM public.machine_session_credentials AS cred\n                WHERE cred.org_id = v_org\n                  AND cred.workspace_id = v_workspace\n                  AND cred.revoked_at IS NOT NULL\n                  AND cred.provider_credential_status = 'delete_pending'\n                  AND cred.provider_vault_id IS NOT NULL\n                  AND cred.provider_credential_id IS NOT NULL\n                  AND cred.provider_cleanup_manual_review_at IS NULL\n                  AND cred.provider_cleanup_attempts < 8\n                  AND cred.provider_cleanup_next_attempt_at <= clock_timestamp()\n                  AND (\n                    cred.provider_cleanup_lease_expires_at IS NULL\n                    OR cred.provider_cleanup_lease_expires_at <= clock_timestamp()\n                  )\n                ORDER BY cred.provider_cleanup_next_attempt_at, cred.created_at, cred.id\n                FOR UPDATE SKIP LOCKED\n                LIMIT p_limit\n            )\n            UPDATE public.machine_session_credentials AS cred\n               SET provider_cleanup_attempts = cred.provider_cleanup_attempts + 1,\n                   provider_cleanup_lease_owner = p_worker_id,\n                   provider_cleanup_lease_expires_at =\n                       clock_timestamp() + make_interval(secs => p_lease_seconds)\n              FROM candidates\n             WHERE cred.id = candidates.id\n            RETURNING cred.id::text, cred.provider_vault_id::text,\n                      cred.provider_credential_id::text;\n        END\n        $function$\n    ")
    op.execute("\n        CREATE OR REPLACE FUNCTION agency_os_private.complete_mcp_vault_cleanup(\n            p_credential_id text, p_provider_credential_id text, p_worker_id text\n        ) RETURNS boolean\n        LANGUAGE plpgsql VOLATILE SECURITY DEFINER\n        SET search_path = pg_catalog, public, agency_os_private\n        AS $function$\n        DECLARE v_count integer; v_org text; v_workspace text;\n        BEGIN\n            SELECT ctx.org_id, ctx.workspace_id INTO v_org, v_workspace\n            FROM agency_os_private.worker_workspace_transaction_context AS ctx\n            JOIN agency_os_private.worker_workspace_capabilities AS cap\n              ON cap.id = ctx.capability_id\n            WHERE ctx.backend_pid = pg_backend_pid()\n              AND ctx.transaction_id = txid_current()\n              AND ctx.worker_id = p_worker_id\n              AND cap.invalidated_at IS NULL\n              AND cap.expires_at > clock_timestamp();\n            IF session_user <> 'agency_os_worker'\n               OR p_credential_id IS NULL OR length(p_credential_id) <> 36\n               OR p_provider_credential_id IS NULL\n               OR p_worker_id IS NULL\n               OR v_org IS NULL OR v_workspace IS NULL\n               OR NOT agency_os_private.worker_has_workspace_context(v_org, v_workspace) THEN\n                RETURN false;\n            END IF;\n            UPDATE public.machine_session_credentials AS cred\n               SET provider_credential_status = 'deleted',\n                   provider_credential_deleted_at = coalesce(\n                       cred.provider_credential_deleted_at, clock_timestamp()\n                   ),\n                   provider_cleanup_completed_at = clock_timestamp(),\n                   provider_cleanup_lease_owner = NULL,\n                   provider_cleanup_lease_expires_at = NULL,\n                   provider_cleanup_last_error_code = NULL\n             WHERE cred.id = p_credential_id\n               AND cred.org_id = v_org AND cred.workspace_id = v_workspace\n               AND cred.revoked_at IS NOT NULL\n               AND cred.provider_credential_status = 'delete_pending'\n               AND cred.provider_credential_id = p_provider_credential_id\n               AND cred.provider_cleanup_lease_owner = p_worker_id\n               AND cred.provider_cleanup_lease_expires_at > clock_timestamp();\n            GET DIAGNOSTICS v_count = ROW_COUNT;\n            IF v_count = 1 THEN\n                INSERT INTO public.audit_events (\n                    id, org_id, workspace_id, actor_user_id, event_type,\n                    resource_type, resource_id, payload, created_at\n                ) VALUES (\n                    gen_random_uuid()::text, v_org, v_workspace, NULL,\n                    'machine_session_credential.provider_archived',\n                    'machine_session_credential', p_credential_id,\n                    jsonb_build_object('provider_credential_id', p_provider_credential_id)::json,\n                    clock_timestamp()\n                );\n            END IF;\n            RETURN v_count = 1;\n        END\n        $function$\n    ")
    op.execute("\n        CREATE OR REPLACE FUNCTION agency_os_private.fail_mcp_vault_cleanup(\n            p_credential_id text, p_provider_credential_id text,\n            p_worker_id text, p_error_code text\n        ) RETURNS boolean\n        LANGUAGE plpgsql VOLATILE SECURITY DEFINER\n        SET search_path = pg_catalog, public, agency_os_private\n        AS $function$\n        DECLARE v_count integer; v_org text; v_workspace text;\n        BEGIN\n            SELECT ctx.org_id, ctx.workspace_id INTO v_org, v_workspace\n            FROM agency_os_private.worker_workspace_transaction_context AS ctx\n            JOIN agency_os_private.worker_workspace_capabilities AS cap\n              ON cap.id = ctx.capability_id\n            WHERE ctx.backend_pid = pg_backend_pid()\n              AND ctx.transaction_id = txid_current()\n              AND ctx.worker_id = p_worker_id\n              AND cap.invalidated_at IS NULL\n              AND cap.expires_at > clock_timestamp();\n            IF session_user <> 'agency_os_worker'\n               OR p_credential_id IS NULL OR length(p_credential_id) <> 36\n               OR p_provider_credential_id IS NULL\n               OR p_worker_id IS NULL OR length(p_worker_id) NOT BETWEEN 1 AND 160\n               OR p_error_code IS NULL OR p_error_code !~ '^[A-Z0-9_]{1,80}$'\n               OR v_org IS NULL OR v_workspace IS NULL\n               OR NOT agency_os_private.worker_has_workspace_context(v_org, v_workspace) THEN\n                RETURN false;\n            END IF;\n            UPDATE public.machine_session_credentials AS cred\n               SET provider_cleanup_last_error_code = p_error_code,\n                   provider_cleanup_manual_review_at = CASE\n                     WHEN cred.provider_cleanup_attempts >= 8 THEN clock_timestamp()\n                     ELSE cred.provider_cleanup_manual_review_at END,\n                   provider_cleanup_next_attempt_at = CASE\n                     WHEN cred.provider_cleanup_attempts >= 8 THEN cred.provider_cleanup_next_attempt_at\n                     ELSE clock_timestamp() + make_interval(secs =>\n                       least(3600, (15 * power(2, least(cred.provider_cleanup_attempts - 1, 8)))::integer)\n                     ) END,\n                   provider_cleanup_lease_owner = NULL,\n                   provider_cleanup_lease_expires_at = NULL\n             WHERE cred.id = p_credential_id\n               AND cred.org_id = v_org AND cred.workspace_id = v_workspace\n               AND cred.revoked_at IS NOT NULL\n               AND cred.provider_credential_status = 'delete_pending'\n               AND cred.provider_credential_id = p_provider_credential_id\n               AND cred.provider_cleanup_lease_owner = p_worker_id\n               AND cred.provider_cleanup_lease_expires_at > clock_timestamp();\n            GET DIAGNOSTICS v_count = ROW_COUNT;\n            RETURN v_count = 1;\n        END\n        $function$\n    ")
    for signature in (
        "claim_mcp_vault_cleanup(text, integer, integer)",
        "complete_mcp_vault_cleanup(text, text, text)",
        "fail_mcp_vault_cleanup(text, text, text, text)",
    ):
        op.execute(f"ALTER FUNCTION agency_os_private.{signature} OWNER TO agency_os_migrator")
        op.execute(f"REVOKE ALL ON FUNCTION agency_os_private.{signature} FROM PUBLIC, agency_os_app")
        op.execute(f"GRANT EXECUTE ON FUNCTION agency_os_private.{signature} TO agency_os_worker")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for signature in (
            "claim_mcp_vault_cleanup(text, integer, integer)",
            "complete_mcp_vault_cleanup(text, text, text)",
            "fail_mcp_vault_cleanup(text, text, text, text)",
        ):
            op.execute(f"REVOKE ALL ON FUNCTION agency_os_private.{signature} FROM PUBLIC, agency_os_worker, agency_os_app")
            op.execute(f"DROP FUNCTION IF EXISTS agency_os_private.{signature}")
        op.execute("DROP INDEX IF EXISTS public.ix_mcp_provider_cleanup_due")
    op.drop_constraint("ck_mcp_provider_cleanup_attempts", "machine_session_credentials", type_="check")
    for column in (
        "provider_cleanup_completed_at", "provider_cleanup_manual_review_at",
        "provider_cleanup_last_error_code", "provider_cleanup_lease_expires_at",
        "provider_cleanup_lease_owner", "provider_cleanup_next_attempt_at",
        "provider_cleanup_attempts",
    ):
        op.drop_column("machine_session_credentials", column)
