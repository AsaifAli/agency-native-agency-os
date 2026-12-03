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

    op.execute("""
        CREATE INDEX ix_mcp_provider_cleanup_due
        ON public.machine_session_credentials
            (org_id, workspace_id, provider_cleanup_next_attempt_at, created_at)
        WHERE provider_credential_status = 'delete_pending'
          AND provider_credential_id IS NOT NULL
          AND provider_cleanup_manual_review_at IS NULL
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.claim_mcp_vault_cleanup(
            p_worker_id text, p_limit integer DEFAULT 1, p_lease_seconds integer DEFAULT 300
        )
        RETURNS TABLE(credential_id text, vault_id text, provider_credential_id text)
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE v_org text; v_workspace text;
        BEGIN
            SELECT ctx.org_id, ctx.workspace_id INTO v_org, v_workspace
            FROM agency_os_private.worker_workspace_transaction_context AS ctx
            JOIN agency_os_private.worker_workspace_capabilities AS cap
              ON cap.id = ctx.capability_id
            WHERE ctx.backend_pid = pg_backend_pid()
              AND ctx.transaction_id = txid_current()
              AND ctx.worker_id = p_worker_id
              AND cap.invalidated_at IS NULL
              AND cap.expires_at > clock_timestamp();
            IF session_user <> 'agency_os_worker'
               OR p_worker_id IS NULL OR length(p_worker_id) NOT BETWEEN 1 AND 160
               OR p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 10
               OR p_lease_seconds IS NULL OR p_lease_seconds NOT BETWEEN 15 AND 300
               OR v_org IS NULL OR v_workspace IS NULL
               OR NOT agency_os_private.worker_has_workspace_context(v_org, v_workspace) THEN
                RAISE EXCEPTION 'invalid or unauthorized Vault cleanup claim'
                    USING ERRCODE = '42501';
            END IF;

            -- A worker crash on its final permitted attempt must become visible
            -- for manual review after the abandoned lease expires.
            UPDATE public.machine_session_credentials AS cred
               SET provider_cleanup_manual_review_at = clock_timestamp(),
                   provider_cleanup_last_error_code = 'CLEANUP_ATTEMPTS_EXHAUSTED',
                   provider_cleanup_lease_owner = NULL,
                   provider_cleanup_lease_expires_at = NULL
             WHERE cred.org_id = v_org AND cred.workspace_id = v_workspace
               AND cred.provider_credential_status = 'delete_pending'
               AND cred.provider_cleanup_attempts >= 8
               AND cred.provider_cleanup_manual_review_at IS NULL
               AND cred.provider_cleanup_lease_expires_at <= clock_timestamp();

            RETURN QUERY
            WITH candidates AS (
                SELECT cred.id
                FROM public.machine_session_credentials AS cred
                WHERE cred.org_id = v_org
                  AND cred.workspace_id = v_workspace
                  AND cred.revoked_at IS NOT NULL
                  AND cred.provider_credential_status = 'delete_pending'
                  AND cred.provider_vault_id IS NOT NULL
                  AND cred.provider_credential_id IS NOT NULL
                  AND cred.provider_cleanup_manual_review_at IS NULL
                  AND cred.provider_cleanup_attempts < 8
                  AND cred.provider_cleanup_next_attempt_at <= clock_timestamp()
                  AND (
                    cred.provider_cleanup_lease_expires_at IS NULL
                    OR cred.provider_cleanup_lease_expires_at <= clock_timestamp()
                  )
                ORDER BY cred.provider_cleanup_next_attempt_at, cred.created_at, cred.id
                FOR UPDATE SKIP LOCKED
                LIMIT p_limit
            )
            UPDATE public.machine_session_credentials AS cred
               SET provider_cleanup_attempts = cred.provider_cleanup_attempts + 1,
                   provider_cleanup_lease_owner = p_worker_id,
                   provider_cleanup_lease_expires_at =
                       clock_timestamp() + make_interval(secs => p_lease_seconds)
              FROM candidates
             WHERE cred.id = candidates.id
            RETURNING cred.id::text, cred.provider_vault_id::text,
                      cred.provider_credential_id::text;
        END
        $function$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.complete_mcp_vault_cleanup(
            p_credential_id text, p_provider_credential_id text, p_worker_id text
        ) RETURNS boolean
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE v_count integer; v_org text; v_workspace text;
        BEGIN
            SELECT ctx.org_id, ctx.workspace_id INTO v_org, v_workspace
            FROM agency_os_private.worker_workspace_transaction_context AS ctx
            JOIN agency_os_private.worker_workspace_capabilities AS cap
              ON cap.id = ctx.capability_id
            WHERE ctx.backend_pid = pg_backend_pid()
              AND ctx.transaction_id = txid_current()
              AND ctx.worker_id = p_worker_id
              AND cap.invalidated_at IS NULL
              AND cap.expires_at > clock_timestamp();
            IF session_user <> 'agency_os_worker'
               OR p_credential_id IS NULL OR length(p_credential_id) <> 36
               OR p_provider_credential_id IS NULL
               OR p_worker_id IS NULL
               OR v_org IS NULL OR v_workspace IS NULL
               OR NOT agency_os_private.worker_has_workspace_context(v_org, v_workspace) THEN
                RETURN false;
            END IF;
            UPDATE public.machine_session_credentials AS cred
               SET provider_credential_status = 'deleted',
                   provider_credential_deleted_at = coalesce(
                       cred.provider_credential_deleted_at, clock_timestamp()
                   ),
                   provider_cleanup_completed_at = clock_timestamp(),
                   provider_cleanup_lease_owner = NULL,
                   provider_cleanup_lease_expires_at = NULL,
                   provider_cleanup_last_error_code = NULL
             WHERE cred.id = p_credential_id
               AND cred.org_id = v_org AND cred.workspace_id = v_workspace
               AND cred.revoked_at IS NOT NULL
               AND cred.provider_credential_status = 'delete_pending'
               AND cred.provider_credential_id = p_provider_credential_id
               AND cred.provider_cleanup_lease_owner = p_worker_id
               AND cred.provider_cleanup_lease_expires_at > clock_timestamp();
            GET DIAGNOSTICS v_count = ROW_COUNT;
            IF v_count = 1 THEN
                INSERT INTO public.audit_events (
                    id, org_id, workspace_id, actor_user_id, event_type,
                    resource_type, resource_id, payload, created_at
                ) VALUES (
                    gen_random_uuid()::text, v_org, v_workspace, NULL,
                    'machine_session_credential.provider_archived',
                    'machine_session_credential', p_credential_id,
                    jsonb_build_object('provider_credential_id', p_provider_credential_id)::json,
                    clock_timestamp()
                );
            END IF;
            RETURN v_count = 1;
        END
        $function$
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.fail_mcp_vault_cleanup(
            p_credential_id text, p_provider_credential_id text,
            p_worker_id text, p_error_code text
        ) RETURNS boolean
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE v_count integer; v_org text; v_workspace text;
        BEGIN
            SELECT ctx.org_id, ctx.workspace_id INTO v_org, v_workspace
            FROM agency_os_private.worker_workspace_transaction_context AS ctx
            JOIN agency_os_private.worker_workspace_capabilities AS cap
              ON cap.id = ctx.capability_id
            WHERE ctx.backend_pid = pg_backend_pid()
              AND ctx.transaction_id = txid_current()
              AND ctx.worker_id = p_worker_id
              AND cap.invalidated_at IS NULL
              AND cap.expires_at > clock_timestamp();
            IF session_user <> 'agency_os_worker'
               OR p_credential_id IS NULL OR length(p_credential_id) <> 36
               OR p_provider_credential_id IS NULL
               OR p_worker_id IS NULL OR length(p_worker_id) NOT BETWEEN 1 AND 160
               OR p_error_code IS NULL OR p_error_code !~ '^[A-Z0-9_]{1,80}$'
               OR v_org IS NULL OR v_workspace IS NULL
               OR NOT agency_os_private.worker_has_workspace_context(v_org, v_workspace) THEN
                RETURN false;
            END IF;
            UPDATE public.machine_session_credentials AS cred
               SET provider_cleanup_last_error_code = p_error_code,
                   provider_cleanup_manual_review_at = CASE
                     WHEN cred.provider_cleanup_attempts >= 8 THEN clock_timestamp()
                     ELSE cred.provider_cleanup_manual_review_at END,
                   provider_cleanup_next_attempt_at = CASE
                     WHEN cred.provider_cleanup_attempts >= 8 THEN cred.provider_cleanup_next_attempt_at
                     ELSE clock_timestamp() + make_interval(secs =>
                       least(3600, (15 * power(2, least(cred.provider_cleanup_attempts - 1, 8)))::integer)
                     ) END,
                   provider_cleanup_lease_owner = NULL,
                   provider_cleanup_lease_expires_at = NULL
             WHERE cred.id = p_credential_id
               AND cred.org_id = v_org AND cred.workspace_id = v_workspace
               AND cred.revoked_at IS NOT NULL
               AND cred.provider_credential_status = 'delete_pending'
               AND cred.provider_credential_id = p_provider_credential_id
               AND cred.provider_cleanup_lease_owner = p_worker_id
               AND cred.provider_cleanup_lease_expires_at > clock_timestamp();
            GET DIAGNOSTICS v_count = ROW_COUNT;
            RETURN v_count = 1;
        END
        $function$
    """))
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

               OR v_org IS NULL OR v_workspace IS NULL
               OR NOT agency_os_private.worker_has_workspace_context(v_org, v_workspace) THEN
                RETURN false;
            END IF;
            UPDATE public.machine_session_credentials AS cred
               SET provider_cleanup_last_error_code = p_error_code,
                   provider_cleanup_manual_review_at = CASE
                     WHEN cred.provider_cleanup_attempts >= 8 THEN clock_timestamp()
                     ELSE cred.provider_cleanup_manual_review_at END,
                   provider_cleanup_next_attempt_at = CASE
                     WHEN cred.provider_cleanup_attempts >= 8 THEN cred.provider_cleanup_next_attempt_at
                     ELSE clock_timestamp() + make_interval(secs =>
                       least(3600, (15 * power(2, least(cred.provider_cleanup_attempts - 1, 8)))::integer)
                     ) END,
                   provider_cleanup_lease_owner = NULL,
                   provider_cleanup_lease_expires_at = NULL
             WHERE cred.id = p_credential_id
               AND cred.org_id = v_org AND cred.workspace_id = v_workspace
               AND cred.revoked_at IS NOT NULL
               AND cred.provider_credential_status = 'delete_pending'
               AND cred.provider_credential_id = p_provider_credential_id
               AND cred.provider_cleanup_lease_owner = p_worker_id
               AND cred.provider_cleanup_lease_expires_at > clock_timestamp();
            GET DIAGNOSTICS v_count = ROW_COUNT;
            RETURN v_count = 1;
        END
        $function$
    """)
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
