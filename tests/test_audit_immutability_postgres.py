"""PostgreSQL regression tests for append-only audit event storage."""
import os
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from sqlalchemy.engine import make_url

from app.models import (
    Agent, AuditEvent, DataClass, ExecutionAttempt, Organization,
    ProviderUsageObservation, Task, User, Workspace,
)
from app.execution_service import create_execution
from app.config import settings


def test_audit_events_are_append_only_for_application_and_worker_roles():
    admin_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
    migrator_url = os.getenv("AGENCY_OS_TEST_MIGRATOR_DATABASE_URL")
    app_url = os.getenv("AGENCY_OS_TEST_RLS_DATABASE_URL")
    worker_url = os.getenv("AGENCY_OS_TEST_RLS_WORKER_DATABASE_URL")
    if not all((admin_url, migrator_url, app_url, worker_url)):
        pytest.skip(
            "Set admin, migrator, app and worker PostgreSQL URLs for audit immutability tests"
        )

    for url in (admin_url, migrator_url, app_url, worker_url):
        parsed = make_url(url)
        assert parsed.get_backend_name() == "postgresql"
        assert parsed.database == "agency_os_worker_test", (
            "Safety check: audit immutability tests may only use agency_os_worker_test"
        )

    admin_engine = create_engine(admin_url, pool_pre_ping=True)
    migrator_engine = create_engine(migrator_url, pool_pre_ping=True)
    app_engine = create_engine(app_url, pool_pre_ping=True)
    worker_engine = create_engine(worker_url, pool_pre_ping=True)
    org_id = str(uuid.uuid4())
    event_id = str(uuid.uuid4())

    try:
        with Session(admin_engine) as db:
            db.add(Organization(id=org_id, name="Audit immutability test"))
            db.flush()
            db.add(AuditEvent(
                id=event_id,
                org_id=org_id,
                workspace_id=None,
                actor_user_id=None,
                event_type="test.audit_immutability",
                resource_type="test",
                resource_id=event_id,
                payload={"synthetic": True},
            ))
            db.commit()

        for engine in (app_engine, worker_engine):
            with engine.connect() as connection:
                privileges = connection.execute(text("""
                    SELECT
                        has_table_privilege(current_user, 'public.audit_events', 'UPDATE'),
                        has_table_privilege(current_user, 'public.audit_events', 'DELETE')
                """)).one()
                assert privileges == (False, False)

        # The table owner is not a superuser and must also be unable to rewrite
        # history. The trigger is defense in depth beyond application grants.
        with pytest.raises(DBAPIError):
            with migrator_engine.begin() as connection:
                connection.execute(
                    text("UPDATE public.audit_events SET payload = '{}'::json WHERE id = :id"),
                    {"id": event_id},
                )

        with pytest.raises(DBAPIError):
            with migrator_engine.begin() as connection:
                connection.execute(
                    text("DELETE FROM public.audit_events WHERE id = :id"),
                    {"id": event_id},
                )

        with Session(admin_engine) as db:
            stored = db.query(AuditEvent).filter_by(id=event_id).one()
            assert stored.payload == {"synthetic": True}
    finally:
        # The isolated test bootstrap connection is a PostgreSQL superuser.
        # Production application and worker roles never receive this bypass.
        with admin_engine.begin() as connection:
            connection.execute(
                text("DELETE FROM public.audit_events WHERE id = :id"),
                {"id": event_id},
            )
            connection.execute(
                text("DELETE FROM public.organizations WHERE id = :id"),
                {"id": org_id},
            )
        for engine in (admin_engine, migrator_engine, app_engine, worker_engine):
            engine.dispose()



def test_provider_usage_ledger_rejects_mutation_by_table_owner(monkeypatch):
    """The append-only trigger must protect evidence even from its table owner."""
    # This integration fixture uses only synthetic mock-runtime data.
    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "mock_runtime_enabled", True)
    admin_url = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
    migrator_url = os.getenv("AGENCY_OS_TEST_MIGRATOR_DATABASE_URL")
    if not all((admin_url, migrator_url)):
        pytest.skip("Set admin and migrator PostgreSQL URLs for usage ledger immutability tests")

    for url in (admin_url, migrator_url):
        parsed = make_url(url)
        assert parsed.get_backend_name() == "postgresql"
        assert parsed.database == "agency_os_worker_test", (
            "Safety check: usage ledger immutability tests may only use agency_os_worker_test"
        )

    admin_engine = create_engine(admin_url, pool_pre_ping=True)
    migrator_engine = create_engine(migrator_url, pool_pre_ping=True)
    suffix = uuid.uuid4().hex[:12]
    user = User(email=f"usage-immutability-{suffix}@example.test")
    org = Organization(name=f"Usage ledger immutability {suffix}")
    observation_id = str(uuid.uuid4())

    try:
        with Session(admin_engine) as db:
            db.add_all([user, org])
            db.flush()
            workspace = Workspace(
                id=f"usage-ws-{suffix}", org_id=org.id, name="Usage immutability",
            )
            db.add(workspace)
            db.flush()
            agent = Agent(
                org_id=org.id, workspace_id=workspace.id,
                name=f"Usage agent {suffix}", runtime="mock",
                data_class=DataClass.synthetic, enabled=True,
            )
            task = Task(
                org_id=org.id, workspace_id=workspace.id,
                title="Usage ledger test", description="Synthetic", created_by=user.id,
            )
            db.add_all([agent, task])
            db.flush()
            execution = create_execution(
                db, org_id=org.id, workspace_id=workspace.id,
                task_id=task.id, agent_id=agent.id, requested_by=user.id,
                idempotency_key=f"usage-immutability-{suffix}",
            )
            attempt = ExecutionAttempt(
                execution_id=execution.id, attempt_number=1, runtime="mock",
            )
            db.add(attempt)
            db.flush()
            db.add(ProviderUsageObservation(
                id=observation_id, org_id=org.id, workspace_id=workspace.id,
                execution_id=execution.id, attempt_id=attempt.id,
                provider="mock", provider_session_id=None,
                source="runtime_result", snapshot_sha256="c" * 64,
                usage={"input_tokens": 13, "output_tokens": 5},
                observed_at=datetime.now(timezone.utc),
            ))
            org_id, workspace_id = org.id, workspace.id
            db.commit()

        # The migrator owns the table and has UPDATE/DELETE privileges, so a
        # rejection here proves the trigger rather than ordinary grants/RLS.
        with migrator_engine.connect() as connection:
            privileges = connection.execute(text("""
                SELECT
                    has_table_privilege(current_user, 'public.provider_usage_observations', 'UPDATE'),
                    has_table_privilege(current_user, 'public.provider_usage_observations', 'DELETE')
            """)).one()
            assert tuple(privileges) == (True, True)

        for statement in (
            "UPDATE public.provider_usage_observations SET usage = '{}'::json WHERE id = :id",
            "DELETE FROM public.provider_usage_observations WHERE id = :id",
        ):
            with pytest.raises(DBAPIError, match="append-only"):
                with migrator_engine.begin() as connection:
                    connection.execute(
                        text("SELECT set_config('agency_os.machine_org_id', :org, true)"),
                        {"org": org_id},
                    )
                    connection.execute(
                        text("SELECT set_config('agency_os.machine_workspace_id', :workspace, true)"),
                        {"workspace": workspace_id},
                    )
                    connection.execute(text(statement), {"id": observation_id})

        with Session(admin_engine) as db:
            stored = db.query(ProviderUsageObservation).filter_by(id=observation_id).one()
            assert stored.usage == {"input_tokens": 13, "output_tokens": 5}
    finally:
        # Fixtures are synthetic and this database is disposable CI state.
        # Keep the evidence row: this test's purpose includes verifying that it
        # remains unchanged after rejected owner-level mutation attempts.
        with admin_engine.begin() as connection:
            connection.execute(
                text("DELETE FROM public.provider_usage_observations WHERE id = :id"),
                {"id": observation_id},
            )
            # Keep the synthetic organization/workspace principals: append-only
            # audit events and workspace foreign keys may still reference them.
            # This database is disposable CI state and fixture IDs are unique.
        admin_engine.dispose()
        migrator_engine.dispose()
