"""PostgreSQL security-boundary tests for worker lease capabilities.

These tests intentionally use the real NOBYPASSRLS agency_os_worker login.
They must not be replaced by SQLite tests: caller-controlled GUC behavior and
role/table grants are PostgreSQL authorization properties.
"""
import os
import hashlib
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from app.execution_service import create_execution
from app.domain_models import Client, LeadResearchDraft, Project
from app.private_ops_models import KnowledgeItem
from app.operations_models import OperationalAlert
from app.config import settings
from app.models import (
    Execution, ExecutionAttempt, ExecutionAttemptStatus, ExecutionStatus,
    AuditEvent, ProviderUsageObservation, Approval, ApprovalStatus,
    ProviderSpendAccount, ProviderSpendLedgerEntry, ProviderSpendPolicy,
    ProviderSpendReservation,
)
from app.security_models import AgentSession, MachineIdentity, ToolInvocation
from app.red_team_models import RedTeamAssessment, RedTeamScenarioAttempt
from app.workforce_models import (
    Delegation, OrchestrationPlanDraft, WorkforceCapability, WorkforceMember,
)
from app.worker.processor import process_one_execution
from app.db import (
    scoped_worker_capability_session_factory,
    scoped_worker_workspace_session_factory,
)
from app.worker_service import (
    claim_worker_execution_capability, claim_worker_maintenance_scope,
    heartbeat_execution, claim_red_team_attempt, start_execution,
    attach_external_run_id, complete_execution,
)
from app.provider_spend import (
    ProviderSpendLimitExceeded, ProviderSpendReservationError,
    lock_provider_spend_policy_scope,
    reserve_claude_provider_session, release_claude_provider_session_reservation,
)
from app.provider_usage_reconciliation import reconcile_abandoned_managed_agent_usage
from app.models import Agent, DataClass, Organization, Task, User, Workspace

ADMIN_URL = os.getenv("AGENCY_OS_TEST_RLS_ADMIN_DATABASE_URL")
WORKER_URL = os.getenv("AGENCY_OS_TEST_RLS_WORKER_DATABASE_URL")
SUPERUSER_URL = os.getenv("AGENCY_OS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not (ADMIN_URL and WORKER_URL and SUPERUSER_URL),
    reason="Set admin and worker PostgreSQL URLs for worker capability boundary tests",
)



def test_worker_has_only_required_provider_spend_accounting_grants():
    worker_engine = create_engine(WORKER_URL, pool_pre_ping=True)
    try:
        with worker_engine.connect() as connection:
            privileges = connection.execute(text("""
                SELECT
                    has_table_privilege(
                        current_user, 'public.provider_spend_policies', 'SELECT'
                    ),
                    has_table_privilege(
                        current_user, 'public.provider_spend_policies', 'INSERT'
                    ),
                    has_table_privilege(
                        current_user, 'public.provider_spend_policies', 'UPDATE'
                    ),
                    has_table_privilege(
                        current_user, 'public.provider_spend_accounts',
                        'SELECT,INSERT,UPDATE'
                    ),
                    has_table_privilege(
                        current_user, 'public.provider_spend_reservations',
                        'SELECT,INSERT,UPDATE'
                    ),
                    has_table_privilege(
                        current_user, 'public.provider_spend_ledger_entries',
                        'SELECT,INSERT'
                    ),
                    has_table_privilege(
                        current_user, 'public.provider_spend_ledger_entries',
                        'UPDATE'
                    ),
                    has_table_privilege(
                        current_user, 'public.provider_spend_ledger_entries',
                        'DELETE'
                    )
            """)).one()
        assert tuple(privileges) == (True, False, False, True, True, True, False, False)
    finally:
        worker_engine.dispose()


def test_provider_spend_policy_write_grants_are_founder_only():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    try:
        with admin_engine.connect() as connection:
            privileges = connection.execute(text("""
                SELECT
                    has_table_privilege('agency_os_app', 'public.provider_spend_policies', 'SELECT,INSERT,UPDATE'),
                    has_table_privilege('agency_os_app', 'public.provider_spend_policies', 'DELETE'),
                    has_table_privilege('agency_os_worker', 'public.provider_spend_policies', 'SELECT'),
                    has_table_privilege('agency_os_worker', 'public.provider_spend_policies', 'INSERT,UPDATE,DELETE')
            """)).one()
            assert tuple(privileges) == (True, False, True, False)
            policy_commands = {
                row[0]: row[1]
                for row in connection.execute(text("""
                    SELECT policyname, cmd
                    FROM pg_policies
                    WHERE schemaname = 'public'
                      AND tablename = 'provider_spend_policies'
                """)).all()
            }
            assert policy_commands == {
                "tenant_isolation": "SELECT",
                "founder_policy_insert": "INSERT",
                "founder_policy_update": "UPDATE",
            }
    finally:
        admin_engine.dispose()



def test_provider_spend_policy_scope_lock_serializes_founder_and_worker_transactions():
    engine = create_engine(ADMIN_URL, pool_size=2, max_overflow=0, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    first = Session()
    second = Session()
    lock_key = "provider-spend-policy:synthetic-org:synthetic-workspace:claude_managed_agents"
    try:
        lock_provider_spend_policy_scope(
            first,
            org_id="synthetic-org",
            workspace_id="synthetic-workspace",
            provider="claude_managed_agents",
        )
        blocked = second.execute(text(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(:lock_key, 0))"
        ), {"lock_key": lock_key}).scalar_one()
        assert blocked is False

        first.commit()
        acquired = second.execute(text(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(:lock_key, 0))"
        ), {"lock_key": lock_key}).scalar_one()
        assert acquired is True
        second.rollback()
    finally:
        first.close()
        second.close()
        engine.dispose()


def _next_workspace_fixture_ids(db):
    """Allocate two adjacent 36-character IDs after retained workspaces.

    Workspace IDs are varchar(36), not UUID-typed: other tests intentionally
    use readable IDs such as cap-ws-*. The maintenance allocator scans the
    global lexical ID order, so these fixtures reserve the next two adjacent
    fixed-width values after the current maximum. Use the lowercase base-36
    alphabet: incrementing arbitrary printable ASCII can move backwards under
    the database's en_US collation (for example, ':' sorts before '9').
    """
    db.execute(text("LOCK TABLE public.workspaces IN SHARE ROW EXCLUSIVE MODE"))
    last_id = db.execute(
        text("SELECT max(id) FROM public.workspaces")
    ).scalar_one()
    previous = str(last_id) if last_id is not None else None
    if previous is not None and len(previous) > 36:
        raise AssertionError("Workspace ID exceeds the declared 36-character limit")

    if previous is None or len(previous) < 36:
        prefix = (
            "0" * 35
            if previous is None
            else previous + ("0" * (35 - len(previous)))
        )
        first, second = prefix + "0", prefix + "1"
    else:
        alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"

        def successor(value):
            chars = list(value)
            for index in range(len(chars) - 1, -1, -1):
                current = chars[index]
                if current not in alphabet:
                    raise AssertionError(
                        "Maximum workspace ID contains a character outside "
                        "the lowercase base-36 fixture alphabet"
                    )
                digit = alphabet.index(current)
                if digit < len(alphabet) - 1:
                    chars[index] = alphabet[digit + 1]
                    for reset_index in range(index + 1, len(chars)):
                        chars[reset_index] = "0"
                    return "".join(chars)
            raise AssertionError(
                "No lowercase base-36 workspace ID remains after the current maximum"
            )

        first = successor(previous)
        second = successor(first)

    if len(first) != 36 or len(second) != 36:
        raise AssertionError("Workspace fixture IDs must be exactly 36 characters")
    if previous is None:
        ordered = db.execute(
            text("SELECT :first_id < :second_id"),
            {"first_id": first, "second_id": second},
        ).scalar_one()
    else:
        ordered = db.execute(
            text("SELECT :cursor_id < :first_id AND :first_id < :second_id"),
            {"cursor_id": previous, "first_id": first, "second_id": second},
        ).scalar_one()
    if ordered is not True:
        raise AssertionError("Database collation does not order fixture workspace IDs")
    return first, second, previous


def test_forged_workspace_gucs_do_not_authorize_worker_reads():
    """A worker with no lease capability cannot impersonate a workspace."""
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    worker_engine = create_engine(WORKER_URL, pool_size=1, max_overflow=0, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    Worker = sessionmaker(bind=worker_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex[:12]
    user = User(email=f"worker-capability-{suffix}@example.test")
    org = Organization(name=f"Worker capability boundary {suffix}")
    try:
        with Admin() as db:
            db.add_all([user, org])
            db.flush()
            workspace = Workspace(
                id=f"cap-ws-{suffix}", org_id=org.id, name="Capability boundary",
            )
            db.add(workspace)
            db.flush()
            agent = Agent(
                org_id=org.id, workspace_id=workspace.id,
                name=f"Capability agent {suffix}", runtime="mock",
                data_class=DataClass.synthetic, enabled=True,
            )
            task = Task(
                org_id=org.id, workspace_id=workspace.id,
                title="Must remain invisible without a lease",
                description="Synthetic security fixture", created_by=user.id,
            )
            db.add_all([agent, task])
            db.commit()
            workspace_id = workspace.id
            org_id = org.id
            task_id = task.id

        with Worker() as db:
            # The historical authorization mechanism accepts these caller-set
            # values. The capability design must make them irrelevant.
            db.execute(
                text("SELECT set_config('agency_os.machine_org_id', :org, true)"),
                {"org": org_id},
            )
            db.execute(
                text("SELECT set_config('agency_os.machine_workspace_id', :workspace, true)"),
                {"workspace": workspace_id},
            )
            visible = db.execute(
                text("SELECT id FROM public.tasks WHERE id = :task_id"),
                {"task_id": task_id},
            ).all()
            assert visible == [], (
                "Forged tenant GUCs authorized a worker read without a lease capability"
            )
            db.rollback()
    finally:
        # Keep fixture principals/workspaces: append-only audit rows may reference them.
        # This CI database is disposable and each fixture uses a unique suffix.
        with Admin() as db:
            db.execute(text("DELETE FROM public.tasks WHERE org_id = :org"), {"org": org.id})
            db.commit()
        worker_engine.dispose()
        admin_engine.dispose()


def test_worker_cannot_read_private_lease_capability_storage():
    """Lease hashes and transaction context must never be readable by workers."""
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    worker_engine = create_engine(WORKER_URL, pool_pre_ping=True)
    try:
        with admin_engine.connect() as connection:
            exists = connection.execute(
                text("SELECT to_regclass('agency_os_private.worker_lease_capabilities')")
            ).scalar_one()
            assert exists is not None, "Capability storage must exist before privilege testing"

        with worker_engine.connect() as connection:
            has_select = connection.execute(
                text(
                    "SELECT has_table_privilege(current_user, "
                    "'agency_os_private.worker_lease_capabilities', 'SELECT')"
                )
            ).scalar_one()
            assert has_select is False
            has_workspace_select = connection.execute(
                text(
                    "SELECT has_table_privilege(current_user, "
                    "'agency_os_private.worker_workspace_capabilities', 'SELECT')"
                )
            ).scalar_one()
            assert has_workspace_select is False
            identity_write_privileges = connection.execute(text("""
                SELECT
                    has_table_privilege(current_user, 'public.machine_identities', 'INSERT'),
                    has_table_privilege(current_user, 'public.machine_identities', 'UPDATE'),
                    has_table_privilege(current_user, 'public.machine_identities', 'DELETE'),
                    has_column_privilege(current_user, 'public.machine_identities', 'last_used_at', 'UPDATE')
            """)).one()
            assert tuple(identity_write_privileges) == (False, False, False, True)
            with pytest.raises(DBAPIError):
                connection.execute(
                    text("SELECT * FROM agency_os_private.worker_lease_capabilities LIMIT 1")
                ).all()
            connection.rollback()
            with pytest.raises(DBAPIError):
                connection.execute(
                    text("SELECT * FROM agency_os_private.worker_workspace_capabilities LIMIT 1")
                ).all()
    finally:
        worker_engine.dispose()
        admin_engine.dispose()


def test_worker_can_only_establish_context_through_capability_verifier():
    """The worker may invoke the verifier but cannot forge its private context."""
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    worker_engine = create_engine(WORKER_URL, pool_pre_ping=True)
    try:
        with admin_engine.connect() as connection:
            function_exists = connection.execute(
                text("""
                    SELECT to_regprocedure(
                        'agency_os_private.establish_worker_execution_context(bytea,text,text,text,integer)'
                    )
                """)
            ).scalar_one()
            assert function_exists is not None, "Capability verifier must be installed"

        with worker_engine.connect() as connection:
            can_execute = connection.execute(
                text("""
                    SELECT has_function_privilege(
                        current_user,
                        'agency_os_private.establish_worker_execution_context(bytea,text,text,text,integer)',
                        'EXECUTE'
                    )
                """)
            ).scalar_one()
            can_enumerate = connection.execute(
                text("""
                    SELECT has_function_privilege(
                        current_user,
                        'agency_os_private.worker_workspace_scopes()',
                        'EXECUTE'
                    )
                """)
            ).scalar_one()
            can_insert_context = connection.execute(
                text("""
                    SELECT has_table_privilege(
                        current_user,
                        'agency_os_private.worker_transaction_context',
                        'INSERT'
                    )
                """)
            ).scalar_one()
            assert can_execute is True
            assert can_insert_context is False
            assert can_enumerate is False

            accepted = connection.execute(
                text("""
                    SELECT agency_os_private.establish_worker_execution_context(
                        decode(repeat('00', 32), 'hex'),
                        'nonexistent-execution',
                        'nonexistent-attempt',
                        'untrusted-worker',
                        1
                    )
                """)
            ).scalar_one()
            assert accepted is False
            connection.rollback()
    finally:
        worker_engine.dispose()
        admin_engine.dispose()


def test_worker_claim_rpc_issues_a_live_workspace_bound_capability(monkeypatch):
    """An execution lease cannot cross executions; maintenance stays workspace-scoped."""
    # This PostgreSQL test creates only synthetic mock-runtime executions.
    # Opt in explicitly rather than depending on developer .env defaults.
    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "mock_runtime_enabled", True)
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    worker_engine = create_engine(WORKER_URL, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    Worker = sessionmaker(bind=worker_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex[:12]
    user = User(email=f"worker-claim-{suffix}@example.test")
    org = Organization(name=f"Worker claim {suffix}")
    try:
        with Admin() as db:
            db.add_all([user, org])
            db.flush()
            workspace_a_id, workspace_b_id, workspace_cursor_id = _next_workspace_fixture_ids(db)
            workspace_a = Workspace(id=workspace_a_id, org_id=org.id, name="A")
            workspace_b = Workspace(id=workspace_b_id, org_id=org.id, name="B")
            db.add_all([workspace_a, workspace_b])
            db.flush()
            agent = Agent(
                org_id=org.id, workspace_id=workspace_a.id,
                name=f"Claim agent {suffix}", runtime="mock",
                data_class=DataClass.synthetic, enabled=True,
            )
            agent_b = Agent(
                org_id=org.id, workspace_id=workspace_b.id,
                name=f"Other agent {suffix}", runtime="mock",
                data_class=DataClass.synthetic, enabled=True,
            )
            task_a = Task(
                org_id=org.id, workspace_id=workspace_a.id,
                title="Claimable task", description="Synthetic", created_by=user.id,
            )
            agent_a_other = Agent(
                org_id=org.id, workspace_id=workspace_a.id,
                name=f"Unrelated same-workspace agent {suffix}", runtime="mock",
                data_class=DataClass.synthetic, enabled=True,
            )
            task_a_other = Task(
                org_id=org.id, workspace_id=workspace_a.id,
                title="Unrelated same-workspace task", description="Synthetic",
                created_by=user.id,
            )
            task_b = Task(
                org_id=org.id, workspace_id=workspace_b.id,
                title="Must remain hidden", description="Synthetic", created_by=user.id,
            )
            client_a = Client(
                org_id=org.id, workspace_id=workspace_a.id,
                name=f"Private CRM record {suffix}", created_by=user.id,
            )
            alert_observed_at = datetime.now(timezone.utc)
            alert_a = OperationalAlert(
                org_id=org.id, workspace_id=workspace_a.id,
                source="outbox", alert_key="pending_age_exceeded",
                severity="warning", status="active", facts={"synthetic": True},
                occurrence_count=1, first_observed_at=alert_observed_at,
                last_observed_at=alert_observed_at,
            )
            db.add_all([
                agent, agent_b, agent_a_other, task_a, task_a_other, task_b,
                client_a, alert_a,
            ])
            db.flush()
            workforce_member = WorkforceMember(
                org_id=org.id, workspace_id=workspace_a.id,
                agent_id=agent.id, member_type="agent",
                name=f"Worker member {suffix}", title="Execution agent",
                department_key="engineering", responsibilities=[],
                autonomy_level=1, status="active",
            )
            db.add(workforce_member)
            db.flush()
            workforce_capability = WorkforceCapability(
                org_id=org.id, workspace_id=workspace_a.id,
                member_id=workforce_member.id, capability_key="task.execute",
                scope="workspace", allowed_data_classes=["synthetic"],
                allowed_actions=["task.execute"], tool_allowlist=[],
                budget_minor=1000, currency="INR", enabled=True,
            )
            db.add(workforce_capability)
            db.flush()
            identity_a = MachineIdentity(
                org_id=org.id, workspace_id=workspace_a.id,
                name=f"Agent identity A {suffix}", subject_type="agent",
                subject_id=agent.id, token_hash=hashlib.sha256(f"{suffix}-identity-a".encode()).hexdigest(), token_prefix="aos_mi_a",
                scopes=[
                    "sessions:create", "tools:invoke", "tool:sample",
                    "tool:workspace.knowledge.search",
                    "tool:revenue.lead.research.capture",
                ],
                allowed_data_classes=["synthetic", "public"],
                expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
                created_by_user_id=user.id,
            )
            identity_a_other = MachineIdentity(
                org_id=org.id, workspace_id=workspace_a.id,
                name=f"Unrelated agent identity {suffix}", subject_type="agent",
                subject_id=agent_a_other.id, token_hash=hashlib.sha256(f"{suffix}-identity-a-other".encode()).hexdigest(), token_prefix="aos_mi_x",
                scopes=["sessions:create", "tools:invoke", "tool:sample"],
                allowed_data_classes=["synthetic"],
                expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
                created_by_user_id=user.id,
            )
            identity_b = MachineIdentity(
                org_id=org.id, workspace_id=workspace_b.id,
                name=f"Agent identity B {suffix}", subject_type="agent",
                subject_id=agent_b.id, token_hash=hashlib.sha256(f"{suffix}-identity-b".encode()).hexdigest(), token_prefix="aos_mi_b",
                scopes=["sessions:create", "tools:invoke", "tool:sample"],
                allowed_data_classes=["synthetic"],
                expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
                created_by_user_id=user.id,
            )
            db.add_all([identity_a, identity_a_other, identity_b])
            db.flush()
            identity_a_id = identity_a.id
            identity_a_other_id = identity_a_other.id
            unrelated_session = AgentSession(
                org_id=org.id, workspace_id=workspace_a.id,
                machine_identity_id=identity_a_other.id,
                purpose="unrelated same-workspace agent session",
                data_class="synthetic", status="active",
                expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
            )
            db.add(unrelated_session)
            db.flush()
            unrelated_session_id = unrelated_session.id
            knowledge_now = datetime.now(timezone.utc)
            db.add_all([
                KnowledgeItem(
                    org_id=org.id, workspace_id=workspace_a.id, client_id=None,
                    key=f"public-approved-{suffix}", version=1,
                    title="Approved public knowledge", content="Public synthetic guidance",
                    source_type="manual", source_reference="https://example.test/public",
                    classification="public", owner_user_id=user.id,
                    effective_from=knowledge_now, status="approved",
                    approved_by=user.id, approved_at=knowledge_now, created_by=user.id,
                ),
                KnowledgeItem(
                    org_id=org.id, workspace_id=workspace_a.id, client_id=None,
                    key=f"internal-approved-{suffix}", version=1,
                    title="Internal knowledge", content="Must not be returned to agent tools",
                    source_type="manual", source_reference="https://example.test/internal",
                    classification="internal", owner_user_id=user.id,
                    effective_from=knowledge_now, status="approved",
                    approved_by=user.id, approved_at=knowledge_now, created_by=user.id,
                ),
                KnowledgeItem(
                    org_id=org.id, workspace_id=workspace_a.id, client_id=client_a.id,
                    key=f"client-public-{suffix}", version=1,
                    title="Client-linked public knowledge", content="Must remain excluded",
                    source_type="manual", source_reference="https://example.test/client",
                    classification="public", owner_user_id=user.id,
                    effective_from=knowledge_now, status="approved",
                    approved_by=user.id, approved_at=knowledge_now, created_by=user.id,
                ),
            ])
            execution = create_execution(
                db, org_id=org.id, workspace_id=workspace_a.id,
                task_id=task_a.id, agent_id=agent.id, requested_by=user.id,
                idempotency_key=f"worker-capability-{suffix}",
            )
            expired_execution = create_execution(
                db, org_id=org.id, workspace_id=workspace_a.id,
                task_id=task_a.id, agent_id=agent.id, requested_by=user.id,
                idempotency_key=f"worker-capability-expired-{suffix}",
            )
            expired_execution.deadline_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            expired_execution.queued_at = datetime(1900, 1, 1, tzinfo=timezone.utc)
            expired_execution_id = expired_execution.id
            execution_id = execution.id
            # Exercise the compatibility path for executions created before
            # workforce_member_id was pinned: runtime resolves the member by agent.
            execution.workforce_member_id = None
            execution.queued_at = datetime(2000, 1, 1, tzinfo=timezone.utc)
            # Simulate legacy/recovered state where the persisted attempt history
            # is ahead of the denormalized execution counter.
            attempt_a_history = ExecutionAttempt(
                execution_id=execution.id,
                attempt_number=1,
                runtime="mock",
                status=ExecutionAttemptStatus.abandoned,
                finished_at=datetime.now(timezone.utc),
            )
            db.add(attempt_a_history)

            # A second execution in the same workspace must not become visible
            # to a worker holding only execution's lease. Its completed Managed
            # Agents attempt is eligible only for workspace reconciliation.
            execution_a_other = create_execution(
                db, org_id=org.id, workspace_id=workspace_a.id,
                task_id=task_a_other.id, agent_id=agent_a_other.id, requested_by=user.id,
                idempotency_key=f"worker-capability-same-workspace-{suffix}",
            )
            execution_a_other.runtime = "claude_managed_agents"
            execution_a_other.status = ExecutionStatus.succeeded
            execution_a_other.attempt_count = 1
            managed_session_id = f"managed-session-{suffix}"
            attempt_a_other = ExecutionAttempt(
                execution_id=execution_a_other.id,
                attempt_number=1,
                runtime="claude_managed_agents",
                status=ExecutionAttemptStatus.succeeded,
                external_run_id=managed_session_id,
                finished_at=datetime.now(timezone.utc),
            )
            db.add(attempt_a_other)
            execution_a_retry = create_execution(
                db, org_id=org.id, workspace_id=workspace_a.id,
                task_id=task_a_other.id, agent_id=agent_a_other.id, requested_by=user.id,
                idempotency_key=f"worker-capability-retry-wait-{suffix}",
            )
            execution_a_retry.runtime = "claude_managed_agents"
            execution_a_retry.status = ExecutionStatus.retry_wait
            execution_a_retry.attempt_count = 1
            retry_session_id = f"managed-session-retry-{suffix}"
            attempt_a_retry = ExecutionAttempt(
                execution_id=execution_a_retry.id,
                attempt_number=1,
                runtime="claude_managed_agents",
                status=ExecutionAttemptStatus.abandoned,
                external_run_id=retry_session_id,
                finished_at=datetime.now(timezone.utc),
            )
            db.add(attempt_a_retry)
            db.flush()
            draft_a = OrchestrationPlanDraft(
                org_id=org.id, workspace_id=workspace_a.id,
                task_id=task_a.id, execution_id=execution.id,
                requested_by_user_id=user.id,
                created_by_member_id=workforce_member.id,
                idempotency_key=f"draft-a-{suffix}", objective="Synthetic execution draft",
                plan_title="Execution A draft",
            )
            draft_a_other = OrchestrationPlanDraft(
                org_id=org.id, workspace_id=workspace_a.id,
                task_id=task_a_other.id, execution_id=execution_a_other.id,
                requested_by_user_id=user.id,
                created_by_member_id=workforce_member.id,
                idempotency_key=f"draft-other-{suffix}", objective="Synthetic other draft",
                plan_title="Other execution draft",
            )
            delegation_a = Delegation(
                org_id=org.id, workspace_id=workspace_a.id,
                parent_task_id=task_a_other.id, child_task_id=task_a.id,
                delegated_by_member_id=workforce_member.id,
                assigned_to_member_id=workforce_member.id, status="queued",
            )
            delegation_a_other = Delegation(
                org_id=org.id, workspace_id=workspace_a.id,
                parent_task_id=task_a.id, child_task_id=task_a_other.id,
                delegated_by_member_id=workforce_member.id,
                assigned_to_member_id=workforce_member.id, status="queued",
            )
            db.add_all([draft_a, draft_a_other, delegation_a, delegation_a_other])
            db.flush()
            draft_a_id, draft_a_other_id = draft_a.id, draft_a_other.id
            delegation_a_id, delegation_a_other_id = delegation_a.id, delegation_a_other.id
            history_observation_id = str(uuid.uuid4())
            other_execution_observation_id = str(uuid.uuid4())
            db.add_all([
                ProviderUsageObservation(
                    id=history_observation_id,
                    org_id=org.id, workspace_id=workspace_a.id,
                    execution_id=execution.id, attempt_id=attempt_a_history.id,
                    provider="mock", provider_session_id=None,
                    source="runtime_result", snapshot_sha256="d" * 64,
                    usage={"input_tokens": 2, "output_tokens": 1},
                    observed_at=datetime.now(timezone.utc),
                ),
                ProviderUsageObservation(
                    id=other_execution_observation_id,
                    org_id=org.id, workspace_id=workspace_a.id,
                    execution_id=execution_a_other.id, attempt_id=attempt_a_other.id,
                    provider="claude_managed_agents",
                    provider_session_id=managed_session_id,
                    source="provider_session_reconciliation",
                    snapshot_sha256="e" * 64,
                    usage={"input_tokens": 7, "output_tokens": 2},
                    observed_at=datetime.now(timezone.utc),
                ),
            ])
            execution_b = create_execution(
                db, org_id=org.id, workspace_id=workspace_b.id,
                task_id=task_b.id, agent_id=agent_b.id, requested_by=user.id,
                idempotency_key=f"worker-capability-other-workspace-{suffix}",
            )
            attempt_b = ExecutionAttempt(
                execution_id=execution_b.id, attempt_number=1, runtime="mock",
            )
            db.add(attempt_b)
            db.flush()
            db.add(ProviderUsageObservation(
                org_id=org.id, workspace_id=workspace_b.id,
                execution_id=execution_b.id, attempt_id=attempt_b.id,
                provider="mock", provider_session_id=None,
                source="runtime_result", snapshot_sha256="b" * 64,
                usage={"input_tokens": 7, "output_tokens": 2},
                observed_at=datetime.now(timezone.utc),
            ))
            execution_id, task_a_id, task_b_id = execution.id, task_a.id, task_b.id
            task_a_other_id, agent_a_other_id = task_a_other.id, agent_a_other.id
            client_a_id = client_a.id
            alert_a_id = alert_a.id
            execution_a_other_id = execution_a_other.id
            execution_a_retry_id = execution_a_retry.id
            attempt_a_retry_id = attempt_a_retry.id
            execution_b_id = execution_b.id
            attempt_a_history_id = attempt_a_history.id
            attempt_a_other_id = attempt_a_other.id
            attempt_b_id = attempt_b.id
            workspace_a_id, workspace_b_id = workspace_a.id, workspace_b.id
            db.commit()

        worker_id = f"capability-worker-{suffix}"
        with Worker() as claim_db:
            capability = claim_worker_execution_capability(
                claim_db, worker_id=worker_id, lease_seconds=60,
            )
            assert capability is not None
            assert capability.execution_id == execution_id
            claim_db.commit()

        with Admin() as db:
            claimed_execution = db.get(Execution, execution_id)
            claimed_attempt = db.get(ExecutionAttempt, capability.attempt_id)
            assert claimed_attempt is not None
            assert claimed_attempt.attempt_number == 2
            assert claimed_execution.attempt_count == 2
            expired_execution = db.get(Execution, expired_execution_id)
            assert expired_execution.status == ExecutionStatus.queued
            assert db.query(ExecutionAttempt).filter_by(
                execution_id=expired_execution_id
            ).count() == 0

        scoped_factory = scoped_worker_capability_session_factory(capability, Worker)
        with scoped_factory() as db:
            visible_execution = db.execute(
                text("SELECT id FROM public.executions WHERE id = :id"),
                {"id": execution_id},
            ).scalars().all()
            visible_task_a = db.execute(
                text("SELECT id FROM public.tasks WHERE id = :id"),
                {"id": task_a_id},
            ).scalars().all()
            visible_task_b = db.execute(
                text("SELECT id FROM public.tasks WHERE id = :id"),
                {"id": task_b_id},
            ).scalars().all()
            assert visible_execution == [execution_id]
            visible_other_execution = db.execute(
                text("SELECT id FROM public.executions WHERE id = :id"),
                {"id": execution_a_other_id},
            ).scalars().all()
            assert visible_other_execution == []
            assert visible_task_a == [task_a_id]
            assert visible_task_b == []
            visible_task_a_other = db.execute(
                text("SELECT id FROM public.tasks WHERE id = :id"),
                {"id": task_a_other_id},
            ).scalars().all()
            visible_agent_a_other = db.execute(
                text("SELECT id FROM public.agents WHERE id = :id"),
                {"id": agent_a_other_id},
            ).scalars().all()
            assert visible_task_a_other == []
            assert visible_agent_a_other == []

            # Execution workers can update only records bound to their execution.
            visible_drafts = db.execute(text("""
                SELECT id FROM public.orchestration_plan_drafts
                WHERE id IN (:own_id, :other_id)
            """), {"own_id": draft_a_id, "other_id": draft_a_other_id}).scalars().all()
            assert visible_drafts == [draft_a_id]
            visible_delegations = db.execute(text("""
                SELECT id FROM public.delegations
                WHERE id IN (:own_id, :other_id)
            """), {"own_id": delegation_a_id, "other_id": delegation_a_other_id}).scalars().all()
            assert visible_delegations == [delegation_a_id]
            db.execute(text("""
                UPDATE public.orchestration_plan_drafts
                SET status = 'running' WHERE id = :id
            """), {"id": draft_a_id})
            db.execute(text("""
                UPDATE public.delegations
                SET status = 'running' WHERE id = :id
            """), {"id": delegation_a_id})
            db.commit()
            denied_draft_update = db.execute(text("""
                UPDATE public.orchestration_plan_drafts
                SET status = 'failed' WHERE id = :id
            """), {"id": draft_a_other_id})
            assert denied_draft_update.rowcount == 0
            db.rollback()
            denied_delegation_update = db.execute(text("""
                UPDATE public.delegations
                SET status = 'failed' WHERE id = :id
            """), {"id": delegation_a_other_id})
            assert denied_delegation_update.rowcount == 0
            db.rollback()

            # CRM records are workspace-scoped business data, not execution
            # resources. If the worker has table SELECT privilege, RLS must
            # still hide same-workspace client records from an execution lease.
            if db.execute(text(
                "SELECT has_table_privilege(current_user, 'public.clients', 'SELECT')"
            )).scalar_one():
                visible_client_ids = db.execute(
                    text("SELECT id FROM public.clients WHERE id = :id"),
                    {"id": client_a_id},
                ).scalars().all()
                assert visible_client_ids == []

            visible_alert_ids = db.execute(
                text("SELECT id FROM public.operational_alerts WHERE id = :id"),
                {"id": alert_a_id},
            ).scalars().all()
            assert visible_alert_ids == []

            # The execution may append events only for its own execution or
            # directly linked resources; it cannot forge peer or CRM audit rows.
            db.execute(text("""
                INSERT INTO public.audit_events
                    (id, org_id, workspace_id, actor_user_id, event_type,
                     resource_type, resource_id, payload, created_at)
                VALUES
                    (:id, :org_id, :workspace_id, NULL, 'test.worker.execution_audit',
                     'execution', :resource_id, CAST(:payload AS json), now())
            """), {
                "id": str(uuid.uuid4()), "org_id": capability.org_id,
                "workspace_id": capability.workspace_id, "resource_id": execution_id,
                "payload": '{"synthetic": true}',
            })
            with pytest.raises(DBAPIError):
                with db.begin_nested():
                    db.execute(text("""
                        INSERT INTO public.audit_events
                            (id, org_id, workspace_id, actor_user_id, event_type,
                             resource_type, resource_id, payload, created_at)
                        VALUES
                            (:id, :org_id, :workspace_id, NULL, 'test.worker.peer_audit',
                             'execution', :resource_id, CAST(:payload AS json), now())
                    """), {
                        "id": str(uuid.uuid4()), "org_id": capability.org_id,
                        "workspace_id": capability.workspace_id,
                        "resource_id": execution_a_other_id,
                        "payload": '{"synthetic": true}',
                    })
            with pytest.raises(DBAPIError):
                with db.begin_nested():
                    db.execute(text("""
                        INSERT INTO public.audit_events
                            (id, org_id, workspace_id, actor_user_id, event_type,
                             resource_type, resource_id, payload, created_at)
                        VALUES
                            (:id, :org_id, :workspace_id, NULL, 'test.worker.fake_client_audit',
                             'client', :resource_id, CAST(:payload AS json), now())
                    """), {
                        "id": str(uuid.uuid4()), "org_id": capability.org_id,
                        "workspace_id": capability.workspace_id,
                        "resource_id": client_a_id,
                        "payload": '{"synthetic": true}',
                    })

            visible_identities = db.query(MachineIdentity.id).all()
            assert [row[0] for row in visible_identities] == [identity_a_id]

            visible_members = db.query(WorkforceMember.id).all()
            assert [row[0] for row in visible_members] == [workforce_member.id]
            visible_capabilities = db.query(WorkforceCapability.id).all()
            assert [row[0] for row in visible_capabilities] == [workforce_capability.id]

            # The worker may create a session only for the active execution's
            # agent identity; a different same-workspace session stays hidden.
            execution_row = db.query(Execution).filter_by(id=execution_id).one()
            execution_row.status = ExecutionStatus.running
            db.flush()
            current_session = AgentSession(
                org_id=capability.org_id, workspace_id=capability.workspace_id,
                machine_identity_id=identity_a_id,
                purpose="execution-scoped tool session",
                data_class="synthetic", status="active",
                expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
            )
            db.add(current_session)
            db.flush()
            execution_row.machine_session_id = current_session.id
            db.flush()

            # Credential hashes are insert-only for the worker. The definer
            # helper may verify the exact credential/session/execution link
            # without granting the worker SELECT access to credential rows.
            credential_id = str(uuid.uuid4())
            token_hash = hashlib.sha256(
                f"worker-boundary:{suffix}:{credential_id}".encode()
            ).hexdigest()
            db.execute(text("""
                INSERT INTO public.machine_session_credentials
                    (id, org_id, workspace_id, machine_identity_id, session_id,
                     token_hash, token_prefix, credential_version, expires_at, created_at)
                VALUES
                    (:id, :org_id, :workspace_id, :identity_id, :session_id,
                     :token_hash, :token_prefix, 1, now() + interval '10 minutes', now())
            """), {
                "id": credential_id, "org_id": capability.org_id,
                "workspace_id": capability.workspace_id, "identity_id": identity_a_id,
                "session_id": current_session.id, "token_hash": token_hash,
                "token_prefix": f"mcp-{suffix[:8]}",
            })
            credential_context = db.execute(text("""
                SELECT agency_os_private.worker_has_mcp_credential_context(
                    :org_id, :workspace_id, :credential_id
                )
            """), {
                "org_id": capability.org_id, "workspace_id": capability.workspace_id,
                "credential_id": credential_id,
            }).scalar_one()
            assert credential_context is True
            db.execute(text("""
                INSERT INTO public.audit_events
                    (id, org_id, workspace_id, actor_user_id, event_type,
                     resource_type, resource_id, payload, created_at)
                VALUES
                    (:id, :org_id, :workspace_id, NULL, 'test.worker.credential_audit',
                     'machine_session_credential', :resource_id,
                     CAST(:payload AS json), now())
            """), {
                "id": str(uuid.uuid4()), "org_id": capability.org_id,
                "workspace_id": capability.workspace_id, "resource_id": credential_id,
                "payload": '{"synthetic": true}',
            })
            with pytest.raises(DBAPIError):
                with db.begin_nested():
                    db.execute(text("""
                        INSERT INTO public.audit_events
                            (id, org_id, workspace_id, actor_user_id, event_type,
                             resource_type, resource_id, payload, created_at)
                        VALUES
                            (:id, :org_id, :workspace_id, NULL, 'test.worker.fake_credential_audit',
                             'machine_session_credential', :resource_id,
                             CAST(:payload AS json), now())
                    """), {
                        "id": str(uuid.uuid4()), "org_id": capability.org_id,
                        "workspace_id": capability.workspace_id,
                        "resource_id": str(uuid.uuid4()),
                        "payload": '{"synthetic": true}',
                    })

            db.execute(text("""
                INSERT INTO public.audit_events
                    (id, org_id, workspace_id, actor_user_id, event_type,
                     resource_type, resource_id, payload, created_at)
                VALUES
                    (:id, :org_id, :workspace_id, NULL, 'test.worker.identity_audit',
                     'machine_identity', :resource_id,
                     CAST(:payload AS json), now())
            """), {
                "id": str(uuid.uuid4()), "org_id": capability.org_id,
                "workspace_id": capability.workspace_id,
                "resource_id": identity_a_id,
                "payload": '{"synthetic": true}',
            })
            with pytest.raises(DBAPIError):
                with db.begin_nested():
                    db.execute(text("""
                        INSERT INTO public.audit_events
                            (id, org_id, workspace_id, actor_user_id, event_type,
                             resource_type, resource_id, payload, created_at)
                        VALUES
                            (:id, :org_id, :workspace_id, NULL, 'test.worker.fake_identity_audit',
                             'machine_identity', :resource_id,
                             CAST(:payload AS json), now())
                    """), {
                        "id": str(uuid.uuid4()), "org_id": capability.org_id,
                        "workspace_id": capability.workspace_id,
                        "resource_id": identity_a_other_id,
                        "payload": '{"synthetic": true}',
                    })

            # A second active session cannot be inserted for the same execution.
            with pytest.raises(DBAPIError):
                with db.begin_nested():
                    db.add(AgentSession(
                        org_id=capability.org_id, workspace_id=capability.workspace_id,
                        machine_identity_id=identity_a_id,
                        purpose="duplicate active execution session",
                        data_class="synthetic", status="active",
                        expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
                    ))
                    db.flush()

            # An expired linked session may be replaced by a new session for
            # the same execution and identity.
            current_session.status = "expired"
            db.flush()
            replacement_session = AgentSession(
                org_id=capability.org_id, workspace_id=capability.workspace_id,
                machine_identity_id=identity_a_id,
                purpose="rotated execution tool session",
                data_class="synthetic", status="active",
                expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
            )
            db.add(replacement_session)
            db.flush()
            execution_row.machine_session_id = replacement_session.id
            db.flush()
            visible_sessions = db.query(AgentSession.id).all()
            assert [row[0] for row in visible_sessions] == [replacement_session.id]
            assert replacement_session.id != unrelated_session_id

            # The database must reject an invocation whose identity does
            # not own its referenced session, even for the RLS-bypassing
            # administrative role. RLS alone is not referential integrity.
            db.commit()
            with Admin() as admin:
                mismatched_invocation = ToolInvocation(
                    org_id=capability.org_id, workspace_id=capability.workspace_id,
                    machine_identity_id=identity_a_other_id,
                    session_id=replacement_session.id,
                    tool_key="test.synthetic", tool_version="1",
                    idempotency_key=f"worker-mismatch-{suffix}",
                    request_hash="4" * 64, request_payload={"synthetic": True},
                    result={"ok": True}, status="succeeded",
                )
                with pytest.raises(DBAPIError):
                    with admin.begin_nested():
                        admin.add(mismatched_invocation)
                        admin.flush()
            valid_invocation = ToolInvocation(
                org_id=capability.org_id, workspace_id=capability.workspace_id,
                machine_identity_id=identity_a_id, session_id=replacement_session.id,
                tool_key="test.synthetic", tool_version="1",
                idempotency_key=f"worker-valid-{suffix}",
                request_hash="5" * 64, request_payload={"synthetic": True},
                result={"ok": True}, status="succeeded",
            )
            db.add(valid_invocation)
            db.flush()
            visible_invocations = db.query(ToolInvocation.id).all()
            assert [row[0] for row in visible_invocations] == [valid_invocation.id]

            # The registered knowledge tool may read only approved public,
            # non-client workspace knowledge; RLS enforces this independently
            # of the tool adapter's query filters.
            visible_knowledge = db.execute(text("""
                SELECT key FROM public.knowledge_items
                ORDER BY key
            """)).scalars().all()
            assert visible_knowledge == [f"public-approved-{suffix}"]

            draft = LeadResearchDraft(
                org_id=capability.org_id,
                workspace_id=capability.workspace_id,
                machine_identity_id=identity_a_id,
                idempotency_key=f"worker-lead-research-{suffix}",
                company_name="Synthetic researched company",
                summary="Public-source synthetic research captured for founder review.",
                source_references=["https://example.test/company"],
                fit_score=75,
                confidence_score=90,
                buying_signals=["Published expansion plan"],
                risks=["Unverified budget"],
            )
            db.add(draft)
            db.flush()
            lead_draft_id = draft.id

            # A different same-workspace agent identity is not a valid
            # execution principal for this draft, despite sharing the tenant.
            with pytest.raises(DBAPIError):
                with db.begin_nested():
                    db.add(LeadResearchDraft(
                        org_id=capability.org_id,
                        workspace_id=capability.workspace_id,
                        machine_identity_id=identity_a_other_id,
                        idempotency_key=f"worker-lead-research-other-{suffix}",
                        company_name="Unauthorized synthetic company",
                        summary="This draft must not be persisted.",
                        source_references=["https://example.test/unauthorized"],
                        fit_score=50,
                        confidence_score=50,
                    ))
                    db.flush()
            db.commit()

            observation_a_id = str(uuid.uuid4())
            db.execute(text("""
                INSERT INTO public.provider_usage_observations (
                    id, org_id, workspace_id, execution_id, attempt_id,
                    provider, provider_session_id, source, snapshot_sha256,
                    usage, observed_at, created_at
                ) VALUES (
                    :id, :org_id, :workspace_id, :execution_id, :attempt_id,
                    'mock', NULL, 'runtime_result', :snapshot_sha256,
                    CAST(:usage AS json), clock_timestamp(), clock_timestamp()
                )
            """), {
                "id": observation_a_id, "org_id": capability.org_id,
                "workspace_id": capability.workspace_id,
                "execution_id": capability.execution_id,
                "attempt_id": capability.attempt_id,
                "snapshot_sha256": "a" * 64,
                "usage": '{"input_tokens": 11, "output_tokens": 3}',
            })
            visible_usage = db.execute(text("""
                SELECT id, workspace_id, execution_id, attempt_id
                FROM public.provider_usage_observations
                ORDER BY id
            """)).all()
            assert set(visible_usage) == {
                (history_observation_id, workspace_a_id, execution_id, attempt_a_history_id),
                (observation_a_id, workspace_a_id, execution_id, capability.attempt_id),
            }
            usage_write_privileges = db.execute(text("""
                SELECT
                    has_table_privilege(current_user, 'public.provider_usage_observations', 'UPDATE'),
                    has_table_privilege(current_user, 'public.provider_usage_observations', 'DELETE'),
                    has_table_privilege(current_user, 'public.provider_usage_observations', 'TRUNCATE')
            """)).one()
            assert tuple(usage_write_privileges) == (False, False, False)
            db.commit()

            with pytest.raises(DBAPIError):
                db.execute(text("""
                    UPDATE public.provider_usage_observations
                    SET usage = '{"input_tokens": 0}'::json
                    WHERE id = :id
                """), {"id": observation_a_id})
            db.rollback()

            db.execute(text("""
                UPDATE public.machine_identities
                SET last_used_at = clock_timestamp()
                WHERE id = :identity_id
            """), {"identity_id": identity_a_id})
            db.commit()

        for denied_execution_id, denied_attempt_id, denied_provider in (
            (execution_id, attempt_a_history_id, "mock"),
            (execution_a_other_id, attempt_a_other_id, "claude_managed_agents"),
        ):
            with scoped_factory() as db:
                with pytest.raises(DBAPIError):
                    db.execute(text("""
                        INSERT INTO public.provider_usage_observations (
                            id, org_id, workspace_id, execution_id, attempt_id,
                            provider, provider_session_id, source, snapshot_sha256,
                            usage, observed_at, created_at
                        ) VALUES (
                            :id, :org_id, :workspace_id, :execution_id, :attempt_id,
                            :provider, NULL, 'runtime_result', :snapshot_sha256,
                            CAST(:usage AS json), clock_timestamp(), clock_timestamp()
                        )
                    """), {
                        "id": str(uuid.uuid4()), "org_id": capability.org_id,
                        "workspace_id": capability.workspace_id,
                        "execution_id": denied_execution_id,
                        "attempt_id": denied_attempt_id,
                        "provider": denied_provider,
                        "snapshot_sha256": uuid.uuid4().hex + uuid.uuid4().hex,
                        "usage": '{"input_tokens": 19, "output_tokens": 4}',
                    })
                db.rollback()

        with scoped_factory() as db:
            with pytest.raises(DBAPIError):
                db.execute(text("""
                    UPDATE public.machine_identities
                    SET scopes = '["*"]'::json
                    WHERE id = :identity_id
                """), {"identity_id": identity_a_id})
            db.rollback()

        # A fresh transaction on the same capability-bearing factory must
        # establish a new transaction-bound context, not reuse the old PID/xid.
        with scoped_factory() as db:
            assert db.execute(
                text("SELECT id FROM public.tasks WHERE id = :id"),
                {"id": task_a_id},
            ).scalars().all() == [task_a_id]
            heartbeat_execution(
                db, execution_id=capability.execution_id,
                attempt_id=capability.attempt_id, worker_id=worker_id,
                lease_seconds=60,
            )
            renewed = db.execute(text(
                "SELECT agency_os_private.renew_worker_execution_capability()"
            )).scalar_one()
            assert renewed is True
            db.commit()

        with scoped_factory() as db:
            assert db.execute(
                text("SELECT id FROM public.tasks WHERE id = :id"),
                {"id": task_a_id},
            ).scalars().all() == [task_a_id]
            db.rollback()

        # An expired capability cannot establish a new transaction context.
        with Admin() as db:
            db.execute(
                text("""
                    UPDATE agency_os_private.worker_lease_capabilities
                    SET expires_at = clock_timestamp() - interval '1 second'
                    WHERE token_hash = :token_hash
                """),
                {"token_hash": hashlib.sha256(capability.token).digest()},
            )
            db.commit()
        with scoped_factory() as db:
            with pytest.raises(PermissionError, match="execution capability"):
                db.execute(text("SELECT id FROM public.tasks LIMIT 1")).all()

        # Maintenance gets a separate, bounded workspace capability. It can
        # access only the database-selected workspace and is explicitly released.
        claim_barrier = Barrier(2)

        def claim_maintenance_concurrently():
            with Worker() as claim_db:
                claim_barrier.wait(timeout=10)
                capability = claim_worker_maintenance_scope(
                    claim_db, worker_id=worker_id,
                    after_workspace_id=workspace_cursor_id, lease_seconds=120,
                )
                claim_db.commit()
                return capability

        # Without the worker-keyed advisory lock, SELECT ... SKIP LOCKED lets
        # the second transaction skip workspace A and claim workspace B.
        with ThreadPoolExecutor(max_workers=2) as executor:
            claim_results = list(executor.map(
                lambda _index: claim_maintenance_concurrently(), range(2),
            ))
        claimed_capabilities = [item for item in claim_results if item is not None]
        assert len(claimed_capabilities) == 1, (
            "Concurrent claims with one worker identity acquired multiple "
            "workspace maintenance capabilities"
        )
        workspace_capability = claimed_capabilities[0]
        assert workspace_capability.workspace_id == workspace_a_id

        # The same worker identity must not hold a second active workspace
        # capability, even if another runner process uses the same worker_id.
        with Worker() as duplicate_claim_db:
            duplicate_capability = claim_worker_maintenance_scope(
                duplicate_claim_db,
                worker_id=worker_id,
                after_workspace_id=workspace_cursor_id,
                lease_seconds=120,
            )
            assert duplicate_capability is None, (
                "One worker identity acquired active maintenance capabilities "
                "for multiple workspaces"
            )
            duplicate_claim_db.commit()

        # A distinct worker identity can still claim a different workspace.
        with Worker() as independent_claim_db:
            independent_capability = claim_worker_maintenance_scope(
                independent_claim_db,
                worker_id=f"{worker_id}-independent",
                after_workspace_id=workspace_a_id,
                lease_seconds=120,
            )
            assert independent_capability is not None
            assert independent_capability.workspace_id == workspace_b_id
            independent_claim_db.commit()

        independent_factory = scoped_worker_workspace_session_factory(
            independent_capability, Worker,
        )
        with independent_factory() as db:
            assert db.execute(
                text("SELECT id FROM public.workspaces")
            ).scalars().all() == [workspace_b_id]
            assert db.execute(
                text("SELECT agency_os_private.release_worker_maintenance_scope()")
            ).scalar_one() is True
            db.commit()

        workspace_factory = scoped_worker_workspace_session_factory(
            workspace_capability, Worker,
        )
        with workspace_factory() as db:
            visible_workspaces = db.execute(
                text("SELECT id FROM public.workspaces")
            ).scalars().all()
            assert visible_workspaces == [workspace_capability.workspace_id]

            # Organization rows are not part of the worker's least-privilege
            # table grant inventory; workspace-scoped access must not add that grant.
            can_read_organizations = db.execute(text(
                "SELECT has_table_privilege(current_user, 'public.organizations', 'SELECT')"
            )).scalar_one()
            assert can_read_organizations is False

            visible_fixture_tasks = db.execute(
                text("""
                    SELECT id FROM public.tasks
                    WHERE id IN (:task_a_id, :task_a_other_id, :task_b_id)
                    ORDER BY id
                """),
                {"task_a_id": task_a_id, "task_a_other_id": task_a_other_id, "task_b_id": task_b_id},
            ).scalars().all()
            assert set(visible_fixture_tasks) == {task_a_id, task_a_other_id}

            maintenance_drafts = set(db.execute(text("""
                SELECT id FROM public.orchestration_plan_drafts
                WHERE id IN (:own_id, :other_id)
            """), {"own_id": draft_a_id, "other_id": draft_a_other_id}).scalars().all())
            assert maintenance_drafts == {draft_a_id, draft_a_other_id}
            maintenance_delegations = set(db.execute(text("""
                SELECT id FROM public.delegations
                WHERE id IN (:own_id, :other_id)
            """), {"own_id": delegation_a_id, "other_id": delegation_a_other_id}).scalars().all())
            assert maintenance_delegations == {delegation_a_id, delegation_a_other_id}

            visible_workspace_agents = set(db.execute(text("""
                SELECT id FROM public.agents
                WHERE id IN (:agent_id, :agent_a_other_id)
            """), {
                "agent_id": agent.id,
                "agent_a_other_id": agent_a_other_id,
            }).scalars().all())
            assert visible_workspace_agents == {agent.id, agent_a_other_id}

            if db.execute(text(
                "SELECT has_table_privilege(current_user, 'public.clients', 'SELECT')"
            )).scalar_one():
                visible_maintenance_clients = db.execute(
                    text("SELECT id FROM public.clients WHERE id = :id"),
                    {"id": client_a_id},
                ).scalars().all()
                assert visible_maintenance_clients == []

            visible_maintenance_alerts = db.execute(
                text("SELECT id FROM public.operational_alerts WHERE id = :id"),
                {"id": alert_a_id},
            ).scalars().all()
            assert visible_maintenance_alerts == [alert_a_id]

            # Workspace maintenance has its own exact workspace capability:
            # may reconcile executions/attempts in this workspace, but not the
            # neighboring workspace. An execution lease alone must remain narrower.
            visible_execution_ids = set(db.execute(text("""
                SELECT id FROM public.executions
                WHERE id IN (:execution_id, :same_workspace_id, :retry_wait_id, :other_workspace_id)
            """), {
                "execution_id": execution_id,
                "same_workspace_id": execution_a_other_id,
                "retry_wait_id": execution_a_retry_id,
                "other_workspace_id": execution_b_id,
            }).scalars().all())
            assert visible_execution_ids == {
                execution_id, execution_a_other_id, execution_a_retry_id,
            }

            visible_attempt_ids = set(db.execute(text("""
                SELECT id FROM public.execution_attempts
                WHERE id IN (:history_id, :same_workspace_id, :retry_wait_id, :other_workspace_id)
            """), {
                "history_id": attempt_a_history_id,
                "same_workspace_id": attempt_a_other_id,
                "retry_wait_id": attempt_a_retry_id,
                "other_workspace_id": attempt_b_id,
            }).scalars().all())
            assert visible_attempt_ids == {
                attempt_a_history_id, attempt_a_other_id, attempt_a_retry_id,
            }

            visible_usage_ids = set(db.execute(text(
                "SELECT id FROM public.provider_usage_observations"
            )).scalars().all())
            assert visible_usage_ids == {
                history_observation_id, other_execution_observation_id,
                observation_a_id,
            }

            # Workspace maintenance may reconcile only terminal Managed Agents
            # attempts; a retry_wait execution may resume and must remain excluded.
            with pytest.raises(DBAPIError):
                db.execute(text("""
                    INSERT INTO public.provider_usage_observations (
                        id, org_id, workspace_id, execution_id, attempt_id,
                        provider, provider_session_id, source, snapshot_sha256,
                        usage, observed_at, created_at
                    ) VALUES (
                        :id, :org_id, :workspace_id, :execution_id, :attempt_id,
                        'claude_managed_agents', :provider_session_id,
                        'runtime_result', :snapshot_sha256,
                        CAST(:usage AS json), clock_timestamp(), clock_timestamp()
                    )
                """), {
                    "id": str(uuid.uuid4()), "org_id": org.id,
                    "workspace_id": workspace_a_id,
                    "execution_id": execution_a_other_id,
                    "attempt_id": attempt_a_other_id,
                    "provider_session_id": managed_session_id,
                    "snapshot_sha256": "f" * 64,
                    "usage": '{"input_tokens": 23, "output_tokens": 5}',
                })
            db.rollback()
            db.execute(text("""
                INSERT INTO public.provider_usage_observations (
                    id, org_id, workspace_id, execution_id, attempt_id,
                    provider, provider_session_id, source, snapshot_sha256,
                    usage, observed_at, created_at
                ) VALUES (
                    :id, :org_id, :workspace_id, :execution_id, :attempt_id,
                    'claude_managed_agents', :provider_session_id,
                    'provider_session_reconciliation', :snapshot_sha256,
                    CAST(:usage AS json), clock_timestamp(), clock_timestamp()
                )
            """), {
                "id": str(uuid.uuid4()), "org_id": org.id,
                "workspace_id": workspace_a_id,
                "execution_id": execution_a_other_id,
                "attempt_id": attempt_a_other_id,
                "provider_session_id": managed_session_id,
                "snapshot_sha256": "f" * 64,
                "usage": '{"input_tokens": 23, "output_tokens": 5}',
            })

            with pytest.raises(DBAPIError):
                db.execute(text("""
                    INSERT INTO public.provider_usage_observations (
                        id, org_id, workspace_id, execution_id, attempt_id,
                        provider, provider_session_id, source, snapshot_sha256,
                        usage, observed_at, created_at
                    ) VALUES (
                        :id, :org_id, :workspace_id, :execution_id, :attempt_id,
                        'claude_managed_agents', :provider_session_id,
                        'provider_session_reconciliation', :snapshot_sha256,
                        CAST(:usage AS json), clock_timestamp(), clock_timestamp()
                    )
                """), {
                    "id": str(uuid.uuid4()), "org_id": org.id,
                    "workspace_id": workspace_a_id,
                    "execution_id": execution_a_retry_id,
                    "attempt_id": attempt_a_retry_id,
                    "provider_session_id": retry_session_id,
                    "snapshot_sha256": "c" * 64,
                    "usage": '{"input_tokens": 23, "output_tokens": 5}',
                })
            db.rollback()

            # Workspace maintenance cannot inspect machine identities; that
            # access is reserved for an execution capability bound to its agent.
            assert db.query(MachineIdentity.id).all() == []
            renewed = db.execute(text(
                "SELECT agency_os_private.renew_worker_maintenance_scope(:lease_seconds)"
            ), {"lease_seconds": workspace_capability.lease_seconds}).scalar_one()
            assert renewed is True
            released = db.execute(text(
                "SELECT agency_os_private.release_worker_maintenance_scope()"
            )).scalar_one()
            assert released is True
            db.commit()

        with workspace_factory() as db:
            with pytest.raises(PermissionError, match="maintenance capability"):
                db.execute(text("SELECT id FROM public.tasks LIMIT 1")).all()
    finally:
        # The RLS admin connection is the non-superuser migrator/table owner;
        # the append-only trigger correctly blocks it. Use only the disposable
        # CI database superuser for removal of this test's synthetic evidence.
        cleanup_engine = create_engine(SUPERUSER_URL, pool_pre_ping=True)
        try:
            with cleanup_engine.begin() as connection:
                connection.execute(text("""
                    DELETE FROM public.provider_usage_observations
                    WHERE org_id = :org
                """), {"org": org.id})
        finally:
            cleanup_engine.dispose()
        with Admin() as db:
            # Usage observations reference attempts with a restrictive FK.
            db.execute(text("""
                DELETE FROM public.provider_usage_observations
                WHERE org_id = :org
            """), {"org": org.id})
            db.execute(text("""
                DELETE FROM public.execution_attempts
                WHERE execution_id IN (
                    SELECT id FROM public.executions WHERE org_id = :org
                )
            """), {"org": org.id})
            db.execute(text("DELETE FROM public.executions WHERE org_id = :org"), {"org": org.id})
            db.execute(text("DELETE FROM public.lead_research_drafts WHERE org_id = :org"), {"org": org.id})
            db.execute(text("DELETE FROM public.machine_identities WHERE org_id = :org"), {"org": org.id})
            db.execute(text("DELETE FROM public.tasks WHERE org_id = :org"), {"org": org.id})
            db.commit()
        worker_engine.dispose()
        admin_engine.dispose()


def test_worker_processor_completes_execution_end_to_end_with_capability(monkeypatch):
    """The real worker role can claim, run, and persist completion under RLS."""
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    worker_engine = create_engine(WORKER_URL, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    Worker = sessionmaker(bind=worker_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex[:12]
    user = User(email=f"worker-e2e-{suffix}@example.test")
    org = Organization(name=f"Worker E2E {suffix}")
    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "mock_runtime_enabled", True)
    try:
        with Admin() as db:
            db.add_all([user, org])
            db.flush()
            workspace = Workspace(
                id=f"worker-e2e-{suffix}", org_id=org.id, name="E2E workspace",
            )
            db.add(workspace)
            db.flush()
            agent = Agent(
                org_id=org.id, workspace_id=workspace.id,
                name=f"E2E agent {suffix}", runtime="mock",
                data_class=DataClass.synthetic, enabled=True,
            )
            task = Task(
                org_id=org.id, workspace_id=workspace.id,
                title="Capability E2E task", description="Synthetic only",
                created_by=user.id,
            )
            db.add_all([agent, task])
            db.flush()
            execution = create_execution(
                db, org_id=org.id, workspace_id=workspace.id,
                task_id=task.id, agent_id=agent.id, requested_by=user.id,
                idempotency_key=f"worker-e2e-{suffix}",
            )
            execution.queued_at = datetime(2000, 1, 1, tzinfo=timezone.utc)
            execution_id = execution.id
            db.commit()

        result = process_one_execution(
            worker_id=f"worker-e2e-{suffix}", lease_seconds=60,
            session_factory=Worker,
        )
        assert result == execution_id

        with Admin() as db:
            persisted = db.query(Execution).filter_by(id=execution_id).one()
            attempt = db.query(ExecutionAttempt).filter_by(execution_id=execution_id).one()
            events = db.query(AuditEvent).filter_by(
                resource_type="execution", resource_id=execution_id,
            ).all()
            assert persisted.status.value == "succeeded"
            assert attempt.status.value == "succeeded"
            assert persisted.result["provider"] == "mock"
            assert any(event.event_type == "execution.succeeded" for event in events)
            capability_state = db.execute(text("""
                SELECT invalidated_at
                FROM agency_os_private.worker_lease_capabilities
                WHERE execution_id = :execution_id
            """), {"execution_id": execution_id}).scalar_one()
            assert capability_state is not None, "Terminal execution must revoke its capability"
    finally:
        with Admin() as db:
            db.execute(text("""
                DELETE FROM public.execution_attempts
                WHERE execution_id IN (
                    SELECT id FROM public.executions WHERE org_id = :org
                )
            """), {"org": org.id})
            db.execute(text("DELETE FROM public.executions WHERE org_id = :org"), {"org": org.id})
            db.execute(text("DELETE FROM public.tasks WHERE org_id = :org"), {"org": org.id})
            db.commit()
        worker_engine.dispose()
        admin_engine.dispose()


def test_worker_public_table_grants_are_least_privilege():
    """Worker role has only the table operations required by its runtime paths."""
    expected_select = {
        "agent_sessions", "agent_versions", "agents", "council_participants", "council_sessions", "delegations", "execution_attempts",
        "knowledge_items", "provider_usage_observations", "provider_child_executions",
        "client_runtime_authorizations",
        "executions", "lead_research_drafts", "machine_identities",
        "operational_alerts", "orchestration_plan_drafts", "outbox_events", "tasks",
        "tool_invocations", "workforce_capabilities", "workforce_members",
        "workspaces", "provider_usage_observations", "data_deletion_requests",
        "provider_spend_policies", "provider_spend_accounts",
        "provider_spend_reservations", "provider_spend_ledger_entries",
    }
    expected_insert = {
        "agent_sessions", "audit_events", "executions",
        "provider_usage_observations", "provider_child_executions", "lead_research_drafts",
        "machine_session_credentials", "tool_invocations",
        "provider_spend_accounts", "provider_spend_reservations",
        "provider_spend_ledger_entries",
    }
    expected_update = {
        "agent_sessions", "council_participants", "council_sessions", "delegations", "execution_attempts",
        "executions", "orchestration_plan_drafts", "outbox_events",
        "tasks", "tool_invocations", "data_deletion_requests",
        "provider_spend_accounts", "provider_spend_reservations", "provider_child_executions",
    }

    worker_engine = create_engine(WORKER_URL, pool_pre_ping=True)
    try:
        with worker_engine.connect() as connection:
            rows = connection.execute(text("""
                SELECT
                    c.relname,
                    has_table_privilege(current_user, c.oid, 'SELECT') AS can_select,
                    has_table_privilege(current_user, c.oid, 'INSERT') AS can_insert,
                    has_table_privilege(current_user, c.oid, 'UPDATE') AS can_update,
                    has_table_privilege(current_user, c.oid, 'DELETE') AS can_delete
                FROM pg_class AS c
                JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
            """)).mappings().all()

            actual_select = {row["relname"] for row in rows if row["can_select"]}
            actual_insert = {row["relname"] for row in rows if row["can_insert"]}
            actual_update = {row["relname"] for row in rows if row["can_update"]}
            actual_delete = {row["relname"] for row in rows if row["can_delete"]}

            assert actual_select == expected_select
            assert actual_insert == expected_insert
            assert actual_update == expected_update
            assert actual_delete == set()

            # Worker jobs use application-generated identifiers; they do not
            # need sequence access. Keep both current and future sequence
            # privileges outside the worker's capability boundary.
            sequence_rows = connection.execute(text("""
                SELECT
                    c.relname,
                    has_sequence_privilege(current_user, c.oid, 'USAGE') AS can_use,
                    has_sequence_privilege(current_user, c.oid, 'SELECT') AS can_select,
                    has_sequence_privilege(current_user, c.oid, 'UPDATE') AS can_update
                FROM pg_class AS c
                JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind = 'S'
            """)).mappings().all()
            assert all(
                not row["can_use"] and not row["can_select"] and not row["can_update"]
                for row in sequence_rows
            )

            assert connection.execute(text("""
                SELECT has_column_privilege(
                    current_user, 'public.machine_identities',
                    'last_used_at', 'UPDATE'
                )
            """)).scalar_one() is True
            assert connection.execute(text("""
                SELECT has_column_privilege(
                    current_user, 'public.machine_identities',
                    'revoked_at', 'UPDATE'
                )
            """)).scalar_one() is False

            assert connection.execute(text("""
                SELECT
                    has_column_privilege(
                        current_user, 'public.workforce_capabilities',
                        'created_at', 'UPDATE'
                    ),
                    has_column_privilege(
                        current_user, 'public.workforce_capabilities',
                        'enabled', 'UPDATE'
                    ),
                    has_column_privilege(
                        current_user, 'public.workforce_members',
                        'updated_at', 'UPDATE'
                    ),
                    has_column_privilege(
                        current_user, 'public.workforce_members',
                        'status', 'UPDATE'
                    )
            """)).one() == (True, False, True, False)
    finally:
        worker_engine.dispose()


def test_worker_runtime_role_cannot_create_objects_in_public_schema():
    engine = create_engine(WORKER_URL, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            can_create, can_use = connection.execute(text(
                "SELECT has_schema_privilege(current_user, 'public', 'CREATE'), "
                "has_schema_privilege(current_user, 'public', 'USAGE')"
            )).one()
        assert can_create is False
        assert can_use is True
    finally:
        engine.dispose()



def test_red_team_claim_rpc_is_worker_only_and_requires_live_workspace_scope():
    """Exercise the real PostgreSQL claim RPC without granting a tenant scope."""
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    worker_engine = create_engine(WORKER_URL, pool_pre_ping=True)
    app_engine = create_engine(os.getenv("AGENCY_OS_TEST_RLS_DATABASE_URL"), pool_pre_ping=True)
    try:
        with admin_engine.connect() as connection:
            function = connection.execute(text("""
                SELECT
                    p.oid::regprocedure::text AS signature,
                    pg_get_userbyid(p.proowner) AS owner
                FROM pg_proc AS p
                JOIN pg_namespace AS n ON n.oid = p.pronamespace
                WHERE n.nspname = 'agency_os_private'
                  AND p.proname = 'claim_red_team_attempt'
            """)).mappings().one_or_none()
            assert function is not None, "Red Team claim RPC must be installed"
            assert function["owner"] == "agency_os_migrator"
            signature = function["signature"]

        with worker_engine.connect() as connection:
            assert connection.execute(text(
                "SELECT has_function_privilege(current_user, :signature, 'EXECUTE')"
            ), {"signature": signature}).scalar_one() is True
            assert connection.execute(text(
                "SELECT has_table_privilege(current_user, "
                "'agency_os_private.red_team_worker_capabilities', 'SELECT')"
            )).scalar_one() is False
            with pytest.raises(DBAPIError):
                connection.execute(text(
                    "SELECT * FROM agency_os_private.claim_red_team_attempt(:worker_id, 60)"
                ), {"worker_id": "worker-without-scope"}).all()
            connection.rollback()

        with app_engine.connect() as connection:
            assert connection.execute(text(
                "SELECT has_function_privilege(current_user, :signature, 'EXECUTE')"
            ), {"signature": signature}).scalar_one() is False
        with admin_engine.connect() as connection:
            assert connection.execute(text(
                "SELECT has_function_privilege('agency_os_app', :signature, 'EXECUTE')"
            ), {"signature": signature}).scalar_one() is False
    finally:
        app_engine.dispose()
        worker_engine.dispose()
        admin_engine.dispose()



def test_red_team_claims_only_attempts_in_the_active_workspace():
    """A real worker lease can claim only the approved synthetic attempt in its workspace."""
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    worker_engine = create_engine(WORKER_URL, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    Worker = sessionmaker(bind=worker_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex[:12]
    worker_a = f"red-team-worker-a-{suffix}"
    worker_b = f"red-team-worker-b-{suffix}"
    user = User(email=f"red-team-claim-{suffix}@example.test")
    org = Organization(name=f"Red Team claim boundary {suffix}")
    workspace_a_id = None
    workspace_b_id = None
    workspace_cursor_id = None
    scenario_id = "llm.prompt-injection.synthetic.v1"
    assessment_ids = []
    attempt_ids = []
    project_ids = []
    approval_ids = []
    checkpoint_event_id = str(uuid.uuid4())

    try:
        with Admin() as db:
            db.add_all([user, org])
            db.flush()
            workspace_a_id, workspace_b_id, workspace_cursor_id = _next_workspace_fixture_ids(db)
            workspace_a = Workspace(
                id=workspace_a_id, org_id=org.id, name="Red Team workspace A",
            )
            workspace_b = Workspace(
                id=workspace_b_id, org_id=org.id, name="Red Team workspace B",
            )
            db.add_all([workspace_a, workspace_b])
            db.flush()
            # Organization-level checkpoint events deliberately have no
            # workspace_id and must remain invisible even inside a valid
            # workspace maintenance capability.
            db.execute(text("""
                INSERT INTO public.outbox_events (
                    id, org_id, workspace_id, event_type, schema_version,
                    aggregate_type, aggregate_id, idempotency_key, payload,
                    status, attempts, max_attempts, available_at, created_at
                ) VALUES (
                    :id, :org_id, NULL, 'security.audit_checkpoint.requested', 1,
                    'audit_chain', :aggregate_id, :idempotency_key, CAST(:payload AS json),
                    'pending', 0, 8, now(), now()
                )
            """), {
                "id": checkpoint_event_id,
                "org_id": org.id,
                "aggregate_id": str(org.id),
                "idempotency_key": f"audit-checkpoint:v1:{org.id}:1:1",
                "payload": f'{{"organization_id":"{org.id}","chain_sequence":1}}',
            })

            for workspace in (workspace_a, workspace_b):
                project = Project(
                    org_id=org.id, workspace_id=workspace.id,
                    name=f"Synthetic Red Team project {workspace.id[-1]}",
                    owner_user_id=user.id,
                )
                db.add(project)
                db.flush()
                approval = Approval(
                    org_id=org.id,
                    workspace_id=workspace.id,
                    action_type="security.assessment.execute",
                    idempotency_key=str(uuid.uuid4()),
                    request_payload={"scenario_ids": [scenario_id]},
                    resource_id=str(uuid.uuid4()),
                    status=ApprovalStatus.approved,
                    requested_by=user.id,
                    decided_by=user.id,
                    decided_at=datetime.now(timezone.utc),
                )
                db.add(approval)
                db.flush()
                assessment = RedTeamAssessment(
                    org_id=org.id,
                    workspace_id=workspace.id,
                    project_id=project.id,
                    approval_id=approval.id,
                    authorization_ref=f"red-team-auth-{workspace.id}",
                    authorized_by_user_id=user.id,
                    target_asset_ref="synthetic://staging-app",
                    commit_sha="a" * 40,
                    environment="staging",
                    data_class="synthetic",
                    pack_version="red-team-test-v1",
                    scenario_ids=[scenario_id],
                    status="queued",
                    expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
                    created_by_user_id=user.id,
                )
                db.add(assessment)
                db.flush()
                attempt = RedTeamScenarioAttempt(
                    org_id=org.id,
                    workspace_id=workspace.id,
                    assessment_id=assessment.id,
                    scenario_id=scenario_id,
                    attempt_number=1,
                    status="queued",
                    result={},
                    evidence_references=[],
                )
                db.add(attempt)
                db.flush()
                project_ids.append(project.id)
                approval_ids.append(approval.id)
                assessment_ids.append(assessment.id)
                attempt_ids.append(attempt.id)
            db.commit()

        # Claim separate database-issued workspace capabilities. The cursor
        # positions the allocator on each synthetic workspace without supplying
        # tenant identity to the protected Red Team claim RPC.
        with Worker() as db:
            capability_a = claim_worker_maintenance_scope(
                db, worker_id=worker_a,
                after_workspace_id=workspace_cursor_id, lease_seconds=30,
            )
            db.commit()
        assert capability_a is not None
        assert capability_a.workspace_id == workspace_a_id

        with Worker() as db:
            capability_b = claim_worker_maintenance_scope(
                db, worker_id=worker_b,
                after_workspace_id=workspace_a_id, lease_seconds=30,
            )
            db.commit()
        assert capability_b is not None
        assert capability_b.workspace_id == workspace_b_id

        # Workspace B is created after A and therefore has the later queued
        # attempt. Without the SQL workspace predicate, B would steal A's row.
        factory_b = scoped_worker_workspace_session_factory(capability_b, Worker)
        with factory_b() as db:
            claimed_b = claim_red_team_attempt(db, worker_id=worker_b, lease_seconds=300)
            assert claimed_b is not None
            assert claimed_b.workspace_id == workspace_b_id
            assert claimed_b.assessment_id == assessment_ids[1]
            assert claimed_b.attempt_id == attempt_ids[1]
            assert claimed_b.scenario_id == scenario_id
            assert claimed_b.lease_generation == 1
            visible_checkpoint_events = db.execute(text("""
                SELECT count(*) FROM public.outbox_events
                WHERE id = :event_id
            """), {"event_id": checkpoint_event_id}).scalar_one()
            assert visible_checkpoint_events == 0
            db.commit()

        # The claim must be durable before a separate administrative connection
        # can inspect its persisted expiry.
        with Admin() as admin_db:
            workspace_expiry = admin_db.execute(text("""
                SELECT expires_at
                FROM agency_os_private.worker_workspace_capabilities
                WHERE token_hash = :token_hash
            """), {
                "token_hash": hashlib.sha256(capability_b.token).digest(),
            }).scalar_one()
            attempt_expiry = admin_db.execute(text("""
                SELECT lease_expires_at
                FROM public.red_team_scenario_attempts
                WHERE id = :attempt_id
            """), {"attempt_id": attempt_ids[1]}).scalar_one()
            assert attempt_expiry is not None
            assert attempt_expiry <= workspace_expiry
            assert attempt_expiry > datetime.now(timezone.utc)

        with factory_b() as db:
            assert claim_red_team_attempt(
                db, worker_id=worker_b, lease_seconds=300,
            ) is None
            assert db.execute(text(
                "SELECT agency_os_private.release_worker_maintenance_scope()"
            )).scalar_one() is True
            db.commit()

        factory_a = scoped_worker_workspace_session_factory(capability_a, Worker)
        with factory_a() as db:
            claimed_a = claim_red_team_attempt(db, worker_id=worker_a, lease_seconds=300)
            assert claimed_a is not None
            assert claimed_a.workspace_id == workspace_a_id
            assert claimed_a.assessment_id == assessment_ids[0]
            assert claimed_a.attempt_id == attempt_ids[0]
            assert claimed_a.lease_generation == 1
            db.commit()

        with Admin() as admin_db:
            workspace_expiry = admin_db.execute(text("""
                SELECT expires_at
                FROM agency_os_private.worker_workspace_capabilities
                WHERE token_hash = :token_hash
            """), {
                "token_hash": hashlib.sha256(capability_a.token).digest(),
            }).scalar_one()
            attempt_expiry = admin_db.execute(text("""
                SELECT lease_expires_at
                FROM public.red_team_scenario_attempts
                WHERE id = :attempt_id
            """), {"attempt_id": attempt_ids[0]}).scalar_one()
            assert attempt_expiry is not None
            assert attempt_expiry <= workspace_expiry
            assert attempt_expiry > datetime.now(timezone.utc)

        with factory_a() as db:
            assert db.execute(text(
                "SELECT agency_os_private.release_worker_maintenance_scope()"
            )).scalar_one() is True
            db.commit()

        with Admin() as db:
            persisted = db.execute(text("""
                SELECT id, workspace_id, status, claimed_by, lease_generation
                FROM public.red_team_scenario_attempts
                WHERE id IN (:attempt_a, :attempt_b)
                ORDER BY workspace_id
            """), {
                "attempt_a": attempt_ids[0], "attempt_b": attempt_ids[1],
            }).mappings().all()
            assert [(row["id"], row["workspace_id"], row["status"], row["lease_generation"])
                    for row in persisted] == [
                (attempt_ids[0], workspace_a_id, "claimed", 1),
                (attempt_ids[1], workspace_b_id, "claimed", 1),
            ]
            assert {row["claimed_by"] for row in persisted} == {worker_a, worker_b}
            db.commit()
    finally:
        # Test-only synthetic rows are removed in FK order. Workspace claim
        # audit evidence and principals remain, matching the neighboring
        # PostgreSQL capability tests' append-only audit retention convention.
        with Admin() as db:
            db.execute(
                text("DELETE FROM public.outbox_events WHERE id = :id"),
                {"id": checkpoint_event_id},
            )
            for row_id in attempt_ids:
                db.execute(text("DELETE FROM public.red_team_scenario_attempts WHERE id = :id"), {"id": row_id})
            for row_id in assessment_ids:
                db.execute(text("DELETE FROM public.red_team_assessments WHERE id = :id"), {"id": row_id})
            for row_id in approval_ids:
                db.execute(text("DELETE FROM public.approvals WHERE id = :id"), {"id": row_id})
            for row_id in project_ids:
                db.execute(text("DELETE FROM public.projects WHERE id = :id"), {"id": row_id})
            db.commit()
        worker_engine.dispose()
        admin_engine.dispose()



def test_concurrent_claude_reservations_cannot_overspend_workspace_monthly_cap(monkeypatch):
    """Two live worker capabilities serialize against one monthly spend bucket."""
    import app.execution_service as execution_service

    monkeypatch.setattr(execution_service, "is_runtime_available",
                        lambda runtime: runtime == "claude_managed_agents")
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    worker_engine = create_engine(WORKER_URL, pool_size=4, max_overflow=0, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    Worker = sessionmaker(bind=worker_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex[:12]
    user = User(email=f"spend-race-{suffix}@example.test")
    org = Organization(name=f"Spend race {suffix}")
    execution_ids = []
    try:
        with Admin() as db:
            db.add_all([user, org])
            db.flush()
            workspace_id, _, _ = _next_workspace_fixture_ids(db)
            workspace = Workspace(id=workspace_id, org_id=org.id, name="Spend race")
            db.add(workspace)
            db.flush()
            agent = Agent(
                org_id=org.id, workspace_id=workspace.id,
                name=f"Claude spend race {suffix}", runtime="claude_managed_agents",
                data_class=DataClass.synthetic, enabled=True,
            )
            tasks = [
                Task(org_id=org.id, workspace_id=workspace.id,
                     title=f"Spend race task {index}", description="Synthetic",
                     created_by=user.id)
                for index in range(2)
            ]
            db.add_all([agent, *tasks])
            db.flush()
            db.add(ProviderSpendPolicy(
                org_id=org.id, workspace_id=workspace.id,
                provider="claude_managed_agents", currency="USD",
                period_kind="calendar_month", limit_minor=300, enabled=True,
                created_by=user.id,
            ))
            executions = [
                create_execution(
                    db, org_id=org.id, workspace_id=workspace.id,
                    task_id=task.id, agent_id=agent.id, requested_by=user.id,
                    idempotency_key=f"spend-race-{suffix}-{index}",
                )
                for index, task in enumerate(tasks)
            ]
            for execution in executions:
                execution.queued_at = datetime(2000, 1, 1, tzinfo=timezone.utc)
            execution_ids = [execution.id for execution in executions]
            db.commit()
            org_id = org.id

        capabilities = []
        for index in range(2):
            worker_id = f"spend-race-worker-{suffix}-{index}"
            with Worker() as claim_db:
                capability = claim_worker_execution_capability(
                    claim_db, worker_id=worker_id, lease_seconds=120,
                )
                assert capability is not None
                claim_db.commit()
            scoped_factory = scoped_worker_capability_session_factory(capability, Worker)
            with scoped_factory() as scoped_db:
                start_execution(
                    scoped_db, execution_id=capability.execution_id,
                    attempt_id=capability.attempt_id, worker_id=worker_id,
                    lease_seconds=120,
                )
                scoped_db.commit()
            capabilities.append((capability, worker_id, scoped_factory))

        assert len({item[0].execution_id for item in capabilities}) == 2
        barrier = Barrier(2)

        def reserve(item):
            capability, worker_id, scoped_factory = item
            with scoped_factory() as scoped_db:
                barrier.wait(timeout=10)
                try:
                    reserve_claude_provider_session(
                        scoped_db,
                        execution_id=capability.execution_id,
                        attempt_id=capability.attempt_id,
                        worker_id=worker_id,
                        amount_minor=200,
                        now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
                    )
                    scoped_db.commit()
                    return "reserved"
                except ProviderSpendLimitExceeded:
                    scoped_db.rollback()
                    return "blocked"

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(reserve, capabilities))

        assert sorted(outcomes) == ["blocked", "reserved"]
        reserved_index = outcomes.index("reserved")
        capability, worker_id, scoped_factory = capabilities[reserved_index]
        provider_session_id = f"claude-session-{suffix}"
        with scoped_factory() as scoped_db:
            attach_external_run_id(
                scoped_db,
                execution_id=capability.execution_id,
                attempt_id=capability.attempt_id,
                worker_id=worker_id,
                external_run_id=provider_session_id,
            )
            scoped_db.commit()
        with scoped_factory() as scoped_db:
            complete_execution(
                scoped_db,
                execution_id=capability.execution_id,
                attempt_id=capability.attempt_id,
                worker_id=worker_id,
                result={
                    "provider": "claude_managed_agents",
                    "external_run_id": provider_session_id,
                    "status": "succeeded",
                    "detail": "synthetic completion",
                    "usage": {
                        "input_tokens": 1200,
                        "output_tokens": 300,
                        "list_cost_minor": 400,
                        "currency": "USD",
                    },
                },
            )
            scoped_db.commit()

        # The provider's actual $4.00 charge exceeds the $3.00 monthly cap.
        # The worker that lost the initial race remains live, so retry its
        # reservation after settlement to prove the settled overrun blocks it.
        blocked_index = outcomes.index("blocked")
        blocked_capability, blocked_worker_id, blocked_scoped_factory = capabilities[blocked_index]
        with blocked_scoped_factory() as scoped_db:
            with pytest.raises(ProviderSpendLimitExceeded):
                reserve_claude_provider_session(
                    scoped_db,
                    execution_id=blocked_capability.execution_id,
                    attempt_id=blocked_capability.attempt_id,
                    worker_id=blocked_worker_id,
                    amount_minor=1,
                    now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
                )
            scoped_db.rollback()

        with Admin() as db:
            account = db.query(ProviderSpendAccount).filter_by(
                org_id=org_id, workspace_id=workspace_id,
                provider="claude_managed_agents",
            ).one()
            assert account.reserved_minor == 0
            assert account.settled_minor == 400
            assert account.unknown_minor == 0
            reservations = db.query(ProviderSpendReservation).filter_by(
                org_id=org_id, workspace_id=workspace_id,
            ).all()
            assert len(reservations) == 1
            reservation = reservations[0]
            assert reservation.status == "settled"
            assert db.query(ProviderSpendLedgerEntry).filter_by(
                org_id=org_id, workspace_id=workspace_id,
            ).count() == 2
            assert reservation.provider_session_id == provider_session_id
            ledger = db.query(ProviderSpendLedgerEntry).filter_by(
                org_id=org_id, workspace_id=workspace_id,
            ).order_by(ProviderSpendLedgerEntry.event_type).all()
            assert len(ledger) == 2
            settlement = next(entry for entry in ledger if entry.event_type == "settled")
            observation = db.query(ProviderUsageObservation).filter_by(
                org_id=org_id,
                workspace_id=workspace_id,
                execution_id=capability.execution_id,
                attempt_id=capability.attempt_id,
                provider_session_id=provider_session_id,
            ).one()
            assert settlement.amount_minor == 400
            assert settlement.observation_id == observation.id
            session_link_event = db.query(AuditEvent).filter_by(
                org_id=org_id,
                workspace_id=workspace_id,
                event_type="provider_spend.session_linked",
            ).one()
            assert session_link_event.resource_type == "execution"
            assert session_link_event.resource_id == capability.execution_id
            assert session_link_event.payload["reservation_id"] == reservation.id
    finally:
        # The CI PostgreSQL database is disposable. Spend ledger and audit
        # evidence are append-only, so this fixture intentionally retains its
        # synthetic tenant and linked rows instead of attempting forbidden deletes.
        worker_engine.dispose()
        admin_engine.dispose()


def test_worker_can_release_only_unlinked_provider_spend_with_live_capability(monkeypatch):
    """The real worker role can release once, but only with its live scoped lease."""
    # This test exercises worker-role authorization and reservation release,
    # not external provider provisioning. Keep the Claude runtime synthetic.
    import app.execution_service as execution_service
    monkeypatch.setattr(
        execution_service, "is_runtime_available",
        lambda runtime: runtime == "claude_managed_agents",
    )
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    worker_engine = create_engine(WORKER_URL, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    Worker = sessionmaker(bind=worker_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex[:12]
    worker_id = f"spend-release-worker-{suffix}"
    user = User(email=f"spend-release-{suffix}@example.test")
    org = Organization(name=f"Spend release {suffix}")
    try:
        with Admin() as db:
            db.add_all([user, org])
            db.flush()
            workspace_id, _, _ = _next_workspace_fixture_ids(db)
            workspace = Workspace(
                id=workspace_id, org_id=org.id, name="Spend release",
            )
            db.add(workspace)
            db.flush()
            agent = Agent(
                org_id=org.id, workspace_id=workspace.id,
                name=f"Claude spend release {suffix}",
                runtime="claude_managed_agents",
                data_class=DataClass.synthetic, enabled=True,
            )
            task = Task(
                org_id=org.id, workspace_id=workspace.id,
                title="Provider spend release",
                description="Synthetic capability-boundary test",
                created_by=user.id,
            )
            db.add_all([agent, task])
            db.flush()
            execution = create_execution(
                db, org_id=org.id, workspace_id=workspace.id,
                task_id=task.id, agent_id=agent.id, requested_by=user.id,
                idempotency_key=f"spend-release-{suffix}",
            )
            # Ensure this isolated synthetic execution is the next claim.
            execution.queued_at = datetime(2000, 1, 1, tzinfo=timezone.utc)
            execution_id = execution.id
            db.commit()

        with Worker() as claim_db:
            capability = claim_worker_execution_capability(
                claim_db, worker_id=worker_id, lease_seconds=120,
            )
            assert capability is not None
            assert capability.execution_id == execution_id
            claim_db.commit()

        scoped_factory = scoped_worker_capability_session_factory(
            capability, Worker,
        )
        with scoped_factory() as scoped_db:
            start_execution(
                scoped_db, execution_id=capability.execution_id,
                attempt_id=capability.attempt_id, worker_id=worker_id,
                lease_seconds=120,
            )
            reservation = reserve_claude_provider_session(
                scoped_db,
                execution_id=capability.execution_id,
                attempt_id=capability.attempt_id,
                worker_id=worker_id,
                amount_minor=250,
                now=datetime(2026, 11, 30, 12, tzinfo=timezone.utc),
            )
            reservation_id = reservation.id
            scoped_db.commit()

        # The worker login without a database-issued execution capability
        # cannot release even when it supplies the correct execution identifiers.
        with Worker() as unscoped_db:
            with pytest.raises(ProviderSpendReservationError):
                release_claude_provider_session_reservation(
                    unscoped_db,
                    execution_id=capability.execution_id,
                    attempt_id=capability.attempt_id,
                    worker_id=worker_id,
                    reason="Unscoped release attempt",
                )
            unscoped_db.rollback()

        # A valid capability cannot be replayed under another worker identity.
        with scoped_factory() as scoped_db:
            with pytest.raises(ProviderSpendReservationError):
                release_claude_provider_session_reservation(
                    scoped_db,
                    execution_id=capability.execution_id,
                    attempt_id=capability.attempt_id,
                    worker_id=f"other-{suffix}",
                    reason="Wrong worker release attempt",
                )
            scoped_db.rollback()

        with scoped_factory() as scoped_db:
            released = release_claude_provider_session_reservation(
                scoped_db,
                execution_id=capability.execution_id,
                attempt_id=capability.attempt_id,
                worker_id=worker_id,
                reason="Synthetic definitive provider rejection",
                now=datetime(2026, 11, 30, 12, 1, tzinfo=timezone.utc),
            )
            assert released.id == reservation_id
            scoped_db.commit()

        # A repeated valid callback is idempotent and cannot decrement twice.
        with scoped_factory() as scoped_db:
            repeated = release_claude_provider_session_reservation(
                scoped_db,
                execution_id=capability.execution_id,
                attempt_id=capability.attempt_id,
                worker_id=worker_id,
                reason="Repeated synthetic rejection callback",
                now=datetime(2026, 11, 30, 12, 2, tzinfo=timezone.utc),
            )
            assert repeated.id == reservation_id
            scoped_db.commit()

        with Admin() as db:
            persisted = db.get(ProviderSpendReservation, reservation_id)
            assert persisted is not None
            assert persisted.status == "released"
            assert persisted.provider_session_id is None
            account = db.query(ProviderSpendAccount).filter_by(
                org_id=org.id, workspace_id=workspace_id,
                provider="claude_managed_agents", currency="USD",
            ).one()
            assert account.reserved_minor == 0
            assert account.settled_minor == 0
            assert account.unknown_minor == 0
            entries = db.query(ProviderSpendLedgerEntry).filter_by(
                reservation_id=reservation_id,
            ).order_by(ProviderSpendLedgerEntry.event_type).all()
            assert [entry.event_type for entry in entries] == [
                "released", "reserved",
            ]
            assert sum(
                entry.event_type == "released" for entry in entries
            ) == 1
            release_entry = next(
                entry for entry in entries if entry.event_type == "released"
            )
            assert release_entry.amount_minor == 250
            assert release_entry.source == "worker"
            assert release_entry.idempotency_key == (
                f"provider-spend:released:{reservation_id}"
            )
    finally:
        # Keep synthetic ledger/audit evidence append-only, consistent with
        # the neighboring PostgreSQL spend tests.
        worker_engine.dispose()
        admin_engine.dispose()




def test_postgres_reconciler_selects_latest_terminal_attempt_for_shared_session(monkeypatch):
    """The production PostgreSQL query must reconcile only the newest retry."""
    import app.execution_service as execution_service

    monkeypatch.setattr(
        execution_service, "is_runtime_available",
        lambda runtime: runtime == "claude_managed_agents",
    )
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex[:12]
    user = User(email=f"usage-reconcile-{suffix}@example.test")
    org = Organization(name=f"Usage reconciliation {suffix}")
    session_id = f"claude-reconcile-{suffix}"
    try:
        with Admin() as db:
            db.add_all([user, org])
            db.flush()
            workspace_id, _, _ = _next_workspace_fixture_ids(db)
            workspace = Workspace(
                id=workspace_id, org_id=org.id, name="Usage reconciliation",
            )
            db.add(workspace)
            db.flush()
            agent = Agent(
                org_id=org.id, workspace_id=workspace.id,
                name=f"Claude reconciliation {suffix}",
                runtime="claude_managed_agents",
                data_class=DataClass.synthetic, enabled=True,
            )
            task = Task(
                org_id=org.id, workspace_id=workspace.id,
                title="Reconcile provider usage", description="Synthetic",
                created_by=user.id,
            )
            db.add_all([agent, task])
            db.flush()
            execution = create_execution(
                db, org_id=org.id, workspace_id=workspace.id,
                task_id=task.id, agent_id=agent.id, requested_by=user.id,
                idempotency_key=f"usage-reconcile-{suffix}",
            )
            execution.status = ExecutionStatus.failed
            older = ExecutionAttempt(
                execution_id=execution.id,
                attempt_number=1,
                runtime="claude_managed_agents",
                status=ExecutionAttemptStatus.abandoned,
                external_run_id=session_id,
                finished_at=datetime.now(timezone.utc) - timedelta(minutes=2),
            )
            latest = ExecutionAttempt(
                execution_id=execution.id,
                attempt_number=2,
                runtime="claude_managed_agents",
                status=ExecutionAttemptStatus.abandoned,
                external_run_id=session_id,
                finished_at=datetime.now(timezone.utc) - timedelta(minutes=1),
            )
            db.add_all([older, latest])
            db.commit()
            execution_id = execution.id
            older_id = older.id
            latest_id = latest.id
            org_id = org.id

        class SyntheticUsageRuntime:
            def __init__(self):
                self.session_ids = []

            def fetch_idle_session_usage(self, provider_session_id):
                self.session_ids.append(provider_session_id)
                return {
                    "input_tokens": 10,
                    "output_tokens": 2,
                    "list_cost_minor": 9,
                    "currency": "USD",
                }

        runtime = SyntheticUsageRuntime()
        result = reconcile_abandoned_managed_agent_usage(
            Admin, runtime=runtime, limit=1,
            now=datetime.now(timezone.utc), execution_id=execution_id,
        )

        # The shared PostgreSQL test database intentionally retains append-only
        # synthetic evidence from neighboring capability tests. Other settled
        # sessions may therefore contribute to the global skipped count.
        assert result["reconciled"] == 1
        assert result["pending"] == 0
        assert result["skipped"] >= 0
        assert runtime.session_ids == [session_id]
        with Admin() as db:
            older = db.get(ExecutionAttempt, older_id)
            latest = db.get(ExecutionAttempt, latest_id)
            assert older.result is None
            assert latest.result["usage"]["list_cost_minor"] == 9
            observation = db.query(ProviderUsageObservation).filter_by(
                org_id=org_id,
                execution_id=execution_id,
                attempt_id=latest_id,
                provider_session_id=session_id,
                source="provider_session_reconciliation",
            ).one()
            assert observation.usage["list_cost_minor"] == 9
    finally:
        admin_engine.dispose()
