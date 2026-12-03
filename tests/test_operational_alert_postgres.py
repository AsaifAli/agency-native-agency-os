"""PostgreSQL proof for operational-alert RLS, worker guards and outbox writer.

These tests use the real agency_os_worker NOBYPASSRLS role. SQLite migration
tests cannot establish these authorization properties.
"""
import os
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from app.db import scoped_worker_workspace_session_factory
from app.models import Organization, Workspace
from app.worker_service import claim_worker_maintenance_scope

ADMIN_URL = os.getenv("AGENCY_OS_TEST_RLS_ADMIN_DATABASE_URL")
WORKER_URL = os.getenv("AGENCY_OS_TEST_RLS_WORKER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not (ADMIN_URL and WORKER_URL),
    reason="Requires dedicated admin and agency_os_worker PostgreSQL roles",
)


def _fixture():
    suffix = uuid.uuid4().hex[:12]
    org = Organization(name=f"Operational alert PostgreSQL {suffix}")
    # Place this workspace immediately after a unique high-water cursor so the
    # database maintenance claimant selects this fixture, not another tenant.
    workspace_id = f"zzzzzzzzzzzzzzzzzzzzzzzz{suffix}"
    cursor_id = workspace_id[:-1] + chr(ord(workspace_id[-1]) - 1)
    workspace = Workspace(
        id=workspace_id, org_id=None, name=f"Alert workspace {suffix}",
    )
    return suffix, org, workspace, cursor_id


def test_worker_alert_rls_guard_and_outbox_writer_are_workspace_bound():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    worker_engine = create_engine(WORKER_URL, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    Worker = sessionmaker(bind=worker_engine, expire_on_commit=False)
    suffix, org, workspace, cursor_id = _fixture()
    capability = None
    scoped_factory = None
    alert_id = str(uuid.uuid4())
    foreign_alert_id = str(uuid.uuid4())
    observed_at = datetime.now(timezone.utc)
    worker_id = f"alert-worker-{suffix}"

    try:
        with Admin() as db:
            db.add(org)
            db.flush()
            workspace.org_id = org.id
            db.add(workspace)
            db.flush()
            foreign_workspace = Workspace(
                id=f"alert-foreign-{suffix}", org_id=org.id,
                name="Sibling workspace",
            )
            db.add(foreign_workspace)
            db.flush()
            db.execute(text("""
                INSERT INTO public.operational_alerts (
                    id, org_id, workspace_id, source, alert_key, severity,
                    status, facts, occurrence_count, first_observed_at,
                    last_observed_at, created_at, updated_at
                ) VALUES (
                    :id, :org, :workspace, 'outbox', 'pending_age_exceeded',
                    'warning', 'active', '{}'::json, 1, now(), now(), now(), now()
                )
            """), {
                "id": foreign_alert_id, "org": org.id,
                "workspace": foreign_workspace.id,
            })
            db.commit()

        # Confirm worker privileges are intentionally column-scoped.
        with Worker() as db:
            assert db.execute(text("""
                SELECT
                    has_table_privilege(current_user, 'public.operational_alerts', 'SELECT'),
                    has_table_privilege(current_user, 'public.operational_alerts', 'INSERT'),
                    has_table_privilege(current_user, 'public.operational_alerts', 'UPDATE'),
                    has_column_privilege(current_user, 'public.operational_alerts', 'status', 'UPDATE'),
                    has_column_privilege(current_user, 'public.operational_alerts', 'acknowledged_at', 'UPDATE'),
                    has_table_privilege(current_user, 'public.outbox_events', 'INSERT')
            """)).one() == (True, False, False, True, False, False)

            # A valid alert identifier is not enough: the writer rejects an
            # unscoped worker session that has no live workspace capability.
            with pytest.raises(DBAPIError):
                with db.begin_nested():
                    db.execute(text("""
                        SELECT agency_os_private.enqueue_operational_alert_event(
                            :org, :workspace, :alert, 'pending_age_exceeded',
                            'active', 'created', now()
                        )
                    """), {
                        "org": org.id, "workspace": f"alert-foreign-{suffix}",
                        "alert": foreign_alert_id,
                    })

        with Worker() as claim_db:
            capability = claim_worker_maintenance_scope(
                claim_db, worker_id=worker_id,
                after_workspace_id=cursor_id, lease_seconds=120,
            )
            claim_db.commit()
        assert capability is not None
        assert capability.org_id == org.id
        assert capability.workspace_id == workspace.id
        scoped_factory = scoped_worker_workspace_session_factory(capability, Worker)

        with scoped_factory() as db:
            visible_foreign = db.execute(text("""
                SELECT id FROM public.operational_alerts WHERE id = :id
            """), {"id": foreign_alert_id}).scalars().all()
            assert visible_foreign == []

            db.execute(text("""
                INSERT INTO public.operational_alerts (
                    id, org_id, workspace_id, source, alert_key, severity,
                    status, facts, occurrence_count, first_observed_at,
                    last_observed_at, created_at, updated_at
                ) VALUES (
                    :id, :org, :workspace, 'outbox', 'pending_age_exceeded',
                    'warning', 'active', '{"oldest_pending_age_seconds": 1200}'::json,
                    1, :observed, :observed, :observed, :observed
                )
            """), {
                "id": alert_id, "org": org.id, "workspace": workspace.id,
                "observed": observed_at,
            })

            # Worker cannot forge acknowledgement during INSERT; the trigger
            # rejects this even though INSERT privilege includes nullable fields.
            with pytest.raises(DBAPIError):
                with db.begin_nested():
                    db.execute(text("""
                    INSERT INTO public.operational_alerts (
                        id, org_id, workspace_id, source, alert_key, severity,
                        status, facts, occurrence_count, first_observed_at,
                        last_observed_at, acknowledged_by_user_id,
                        acknowledged_at, created_at, updated_at
                    ) VALUES (
                        :id, :org, :workspace, 'outbox', 'expired_leases_detected',
                        'warning', 'acknowledged', '{}'::json, 1, now(), now(),
                        'forged-founder-id', now(), now(), now()
                    )
                """), {
                    "id": str(uuid.uuid4()), "org": org.id,
                    "workspace": workspace.id,
                    })

            # The original active alert remains intact after the rejected write.
            writer = text("""
                SELECT agency_os_private.enqueue_operational_alert_event(
                    :org, :workspace, :alert, 'pending_age_exceeded',
                    'active', 'created', :observed
                )
            """)
            args = {
                "org": org.id, "workspace": workspace.id,
                "alert": alert_id, "observed": observed_at,
            }

            # The privileged writer independently validates the workspace
            # capability, even if a caller supplies a real sibling alert ID.
            with pytest.raises(DBAPIError):
                with db.begin_nested():
                    db.execute(writer, {
                        **args, "workspace": f"alert-foreign-{suffix}",
                        "alert": foreign_alert_id,
                    })

            # Alert state and lifecycle event share the caller transaction.
            rolled_back_alert_id = str(uuid.uuid4())
            try:
                with db.begin_nested():
                    db.execute(text("""
                        INSERT INTO public.operational_alerts (
                            id, org_id, workspace_id, source, alert_key, severity,
                            status, facts, occurrence_count, first_observed_at,
                            last_observed_at, created_at, updated_at
                        ) VALUES (
                            :id, :org, :workspace, 'outbox', 'expired_leases_detected',
                            'warning', 'active', '{}'::json, 1, :observed, :observed,
                            :observed, :observed
                        )
                    """), {
                        "id": rolled_back_alert_id, "org": org.id,
                        "workspace": workspace.id, "observed": observed_at,
                    })
                    db.execute(text("""
                        SELECT agency_os_private.enqueue_operational_alert_event(
                            :org, :workspace, :alert, 'expired_leases_detected',
                            'active', 'created', :observed
                        )
                    """), {
                        "org": org.id, "workspace": workspace.id,
                        "alert": rolled_back_alert_id, "observed": observed_at,
                    })
                    raise RuntimeError("synthetic rollback boundary")
            except RuntimeError as exc:
                assert str(exc) == "synthetic rollback boundary"

            assert db.execute(text("""
                SELECT count(*) FROM public.operational_alerts WHERE id = :id
            """), {"id": rolled_back_alert_id}).scalar_one() == 0
            assert db.execute(text("""
                SELECT count(*) FROM public.outbox_events WHERE aggregate_id = :id
            """), {"id": rolled_back_alert_id}).scalar_one() == 0

            db.execute(writer, args)
            db.execute(writer, args)
            db.flush()
            created_count = db.execute(text("""
                SELECT count(*) FROM public.outbox_events
                WHERE aggregate_type = 'operational_alert'
                  AND aggregate_id = :alert
            """), {"alert": alert_id}).scalar_one()
            assert created_count == 1

            # Status is an allowed worker-maintained column, but the trigger
            # rejects the acknowledgement transition.
            with pytest.raises(DBAPIError):
                with db.begin_nested():
                    db.execute(text("""
                        UPDATE public.operational_alerts
                        SET status = 'acknowledged'
                        WHERE id = :alert
                    """), {"alert": alert_id})

            # Direct acknowledgement columns are not update-granted at all.
            with pytest.raises(DBAPIError):
                with db.begin_nested():
                    db.execute(text("""
                        UPDATE public.operational_alerts
                        SET acknowledged_at = now()
                        WHERE id = :alert
                    """), {"alert": alert_id})

            db.execute(text("""
                UPDATE public.operational_alerts
                SET status = 'resolved', resolved_at = :observed,
                    updated_at = :observed
                WHERE id = :alert
            """), {"observed": observed_at, "alert": alert_id})
            resolve_writer = text("""
                SELECT agency_os_private.enqueue_operational_alert_event(
                    :org, :workspace, :alert, 'pending_age_exceeded',
                    'resolved', 'resolved', :observed
                )
            """)
            db.execute(resolve_writer, args)
            db.execute(resolve_writer, args)
            db.commit()

        with Admin() as db:
            alert = db.execute(text("""
                SELECT status, acknowledged_by_user_id, acknowledged_at, resolved_at
                FROM public.operational_alerts WHERE id = :id
            """), {"id": alert_id}).one()
            assert alert.status == "resolved"
            assert alert.acknowledged_by_user_id is None
            assert alert.acknowledged_at is None
            assert alert.resolved_at is not None
            events = db.execute(text("""
                SELECT idempotency_key, payload->>'transition' AS transition
                FROM public.outbox_events
                WHERE aggregate_type = 'operational_alert'
                  AND aggregate_id = :id
                ORDER BY created_at, id
            """), {"id": alert_id}).all()
            assert len(events) == 2
            assert len({row.idempotency_key for row in events}) == 2
            assert {row.transition for row in events} == {"created", "resolved"}
    finally:
        if capability is not None and scoped_factory is not None:
            try:
                with scoped_factory() as db:
                    released = db.execute(text(
                        "SELECT agency_os_private.release_worker_maintenance_scope()"
                    )).scalar_one()
                    if released is True:
                        db.commit()
                    else:
                        db.rollback()
            except Exception:
                pass
        worker_engine.dispose()
        admin_engine.dispose()
