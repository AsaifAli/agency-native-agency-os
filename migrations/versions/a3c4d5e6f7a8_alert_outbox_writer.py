"""Add a capability-checked SECURITY DEFINER writer for alert outbox events."""

from alembic import op

revision = "a3c4d5e6f7a8"
down_revision = "a2b3c4d5e6f7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("""
        CREATE OR REPLACE FUNCTION agency_os_private.enqueue_operational_alert_event(
            p_org_id text, p_workspace_id text, p_alert_id text,
            p_alert_key text, p_status text, p_transition text,
            p_observed_at timestamptz
        ) RETURNS void
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public, agency_os_private
        AS $function$
        DECLARE
            actor_user_id text := nullif(current_setting('agency_os.user_id', true), '');
            stable_key text;
        BEGIN
            IF p_org_id IS NULL OR p_workspace_id IS NULL OR p_alert_id IS NULL
               OR p_observed_at IS NULL
               OR p_alert_key NOT IN (
                   'pending_age_exceeded', 'expired_leases_detected',
                   'dead_letter_threshold_exceeded', 'exhausted_pending_detected'
               )
               OR p_status NOT IN ('active', 'resolved')
               OR p_transition NOT IN ('created', 'reopened', 'resolved') THEN
                RAISE EXCEPTION 'invalid operational alert event arguments'
                    USING ERRCODE = '22023';
            END IF;

            IF session_user = 'agency_os_worker' THEN
                IF NOT agency_os_private.worker_has_workspace_context(
                    p_org_id, p_workspace_id
                ) THEN
                    RAISE EXCEPTION 'worker workspace capability required'
                        USING ERRCODE = '42501';
                END IF;
            ELSIF NOT agency_os_private.user_has_workspace_access(
                p_org_id, p_workspace_id, actor_user_id
            ) THEN
                RAISE EXCEPTION 'workspace access required'
                    USING ERRCODE = '42501';
            END IF;

            IF NOT EXISTS (
                SELECT 1 FROM public.operational_alerts AS a
                WHERE a.id = p_alert_id
                  AND a.org_id = p_org_id
                  AND a.workspace_id = p_workspace_id
                  AND a.source = 'outbox'
                  AND a.alert_key = p_alert_key
                  AND a.status = p_status
            ) THEN
                RAISE EXCEPTION 'operational alert state does not match event'
                    USING ERRCODE = '23514';
            END IF;

            stable_key := format(
                'operational-alert:%s:%s:%s', p_alert_id, p_transition,
                to_char(p_observed_at AT TIME ZONE 'UTC', 'YYYYMMDD"T"HH24MISS.US')
            );

            INSERT INTO public.outbox_events (
                id, org_id, workspace_id, event_type, schema_version,
                aggregate_type, aggregate_id, idempotency_key, payload,
                status, attempts, max_attempts, available_at, created_at
            ) VALUES (
                gen_random_uuid()::text, p_org_id, p_workspace_id,
                'operations.alert.lifecycle', 1,
                'operational_alert', p_alert_id, stable_key,
                json_build_object(
                    'alert_id', p_alert_id, 'source', 'outbox',
                    'alert_key', p_alert_key, 'status', p_status,
                    'transition', p_transition
                ),
                'pending', 0, 8, p_observed_at, now()
            )
            ON CONFLICT (idempotency_key) DO NOTHING;
        END
        $function$
    """)
    op.execute(
        "ALTER FUNCTION agency_os_private.enqueue_operational_alert_event("
        "text, text, text, text, text, text, timestamptz) OWNER TO agency_os_migrator"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION agency_os_private.enqueue_operational_alert_event("
        "text, text, text, text, text, text, timestamptz) FROM PUBLIC"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION agency_os_private.enqueue_operational_alert_event("
        "text, text, text, text, text, text, timestamptz) TO agency_os_app, agency_os_worker"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(
        "REVOKE ALL ON FUNCTION agency_os_private.enqueue_operational_alert_event("
        "text, text, text, text, text, text, timestamptz) FROM PUBLIC, agency_os_app, agency_os_worker"
    )
    op.execute(
        "DROP FUNCTION agency_os_private.enqueue_operational_alert_event("
        "text, text, text, text, text, text, timestamptz)"
    )
