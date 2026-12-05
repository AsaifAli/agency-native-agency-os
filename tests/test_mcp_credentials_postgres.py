"""PostgreSQL integration tests for the MCP session credential privilege boundary."""
import hashlib
import os
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from app.db import set_rls_context
from app.models import Agent, DataClass, Execution, ExecutionStatus, Organization, Task, User, Workspace
from app.security_models import AgentSession, MachineIdentity, MachineSessionCredential

ADMIN_URL = os.getenv("AGENCY_OS_TEST_RLS_ADMIN_DATABASE_URL")
APP_URL = os.getenv("AGENCY_OS_TEST_RLS_DATABASE_URL")
WORKER_URL = os.getenv("AGENCY_OS_TEST_RLS_WORKER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not (ADMIN_URL and APP_URL and WORKER_URL),
    reason="Dedicated admin, app and worker PostgreSQL URLs are required",
)


def test_mcp_credential_hash_is_not_readable_and_auth_is_database_owned():
    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_pre_ping=True)
    worker_engine = create_engine(WORKER_URL, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex[:12]
    user = User(email=f"mcp-credential-{suffix}@example.test")
    org = Organization(name=f"MCP credential boundary {suffix}")
    now = datetime.now(timezone.utc)
    secret = "mcp-test-secret-" + uuid.uuid4().hex
    token_hash = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    credential_id = str(uuid.uuid4())
    try:
        with Admin() as db:
            db.add_all([user, org])
            db.flush()
            workspace = Workspace(id=f"mcp-ws-{suffix}", org_id=org.id, name="MCP credential workspace")
            db.add(workspace)
            db.flush()
            agent = Agent(
                id=f"mcp-agent-{suffix}", org_id=org.id, workspace_id=workspace.id,
                name="MCP test agent", department="Engineering",
                instructions="Synthetic test only.", runtime="claude_managed_agents",
                data_class=DataClass.public, enabled=True,
            )
            db.add(agent)
            db.flush()
            identity = MachineIdentity(
                id=f"mcp-mi-{suffix}", org_id=org.id, workspace_id=workspace.id,
                name="MCP test identity", subject_type="agent", subject_id=agent.id,
                token_hash=hashlib.sha256(f"identity-{suffix}".encode()).hexdigest(),
                token_prefix="aos_mi_test", scopes=["sessions:create", "tools:invoke"],
                allowed_data_classes=["public"], expires_at=now + timedelta(hours=2),
                created_by_user_id=user.id,
            )
            db.add(identity)
            db.flush()
            session = AgentSession(
                id=f"mcp-session-{suffix}", org_id=org.id, workspace_id=workspace.id,
                machine_identity_id=identity.id, purpose="MCP credential boundary test",
                data_class="public", status="active", created_at=now, last_seen_at=now,
                expires_at=now + timedelta(hours=1),
            )
            db.add(session)
            db.flush()
            task = Task(
                id=f"mcp-task-{suffix}", org_id=org.id, workspace_id=workspace.id,
                title="MCP credential boundary test", created_by=user.id,
            )
            db.add(task)
            db.flush()
            execution = Execution(
                id=f"mcp-exec-{suffix}", org_id=org.id, workspace_id=workspace.id,
                task_id=task.id, agent_id=agent.id, requested_by=user.id,
                idempotency_key=f"mcp-credential-{suffix}", runtime="claude_managed_agents",
                data_class=DataClass.public, status=ExecutionStatus.running,
                machine_session_id=session.id,
            )
            db.add(execution)
            db.flush()
            credential = MachineSessionCredential(
                id=credential_id, org_id=org.id, workspace_id=workspace.id,
                machine_identity_id=identity.id, session_id=session.id,
                token_hash=token_hash, token_prefix="aos_ms_test.",
                credential_version=1, expires_at=now + timedelta(minutes=30),
                request_window_started_at=now, request_count_window=0,
                provider_vault_id="vlt_capacity_test",
                provider_credential_id="vcrd_capacity_test",
                provider_credential_status="active",
            )
            db.add(credential)
            db.commit()
            expected = (org.id, workspace.id, identity.id, session.id)
            joined = db.execute(text("""
                SELECT cred.id, cred.token_hash, cred.revoked_at, cred.expires_at,
                       mi.revoked_at, mi.expires_at, s.status, s.expires_at,
                       s.data_class::text, e.status::text, e.machine_session_id
                FROM public.machine_session_credentials AS cred
                JOIN public.machine_identities AS mi
                  ON mi.id = cred.machine_identity_id
                 AND mi.org_id = cred.org_id
                 AND mi.workspace_id = cred.workspace_id
                JOIN public.agent_sessions AS s
                  ON s.id = cred.session_id
                 AND s.org_id = cred.org_id
                 AND s.workspace_id = cred.workspace_id
                 AND s.machine_identity_id = mi.id
                JOIN public.executions AS e
                  ON e.org_id = cred.org_id
                 AND e.workspace_id = cred.workspace_id
                 AND e.machine_session_id = cred.session_id
                 AND e.status::text = 'running'
                WHERE cred.id = :credential_id
            """), {"credential_id": credential_id}).first()
            assert joined is not None, "MCP auth test fixture must satisfy the live execution join"
            assert joined[1] == token_hash and joined[2] is None and joined[3] > now
            assert joined[4] is None and joined[5] > now
            assert joined[6] == "active" and joined[7] > now
            assert joined[8] in {"synthetic", "public"}
            assert joined[9] == "running" and joined[10] == session.id

        with app_engine.connect() as connection:
            assert connection.execute(text("""
                SELECT has_table_privilege(current_user, 'public.machine_session_credentials', 'SELECT'),
                       has_function_privilege(current_user,
                         'agency_os_private.authenticate_mcp_session_credential(text,text,integer)', 'EXECUTE'),
                       has_function_privilege(current_user,
                         'agency_os_private.is_mcp_session_credential_active(text,text,text,text,text,text)', 'EXECUTE'),
                       has_function_privilege(current_user,
                         'agency_os_private.reserve_mcp_vault_credential_slot(text,integer)', 'EXECUTE'),
                       has_function_privilege(current_user,
                         'agency_os_private.claim_mcp_vault_cleanup(text,integer,integer)', 'EXECUTE'),
                       has_function_privilege(current_user,
                         'agency_os_private.complete_mcp_vault_cleanup(text,text,text)', 'EXECUTE'),
                       has_function_privilege(current_user,
                         'agency_os_private.fail_mcp_vault_cleanup(text,text,text,text)', 'EXECUTE')
            """)).one() == (False, True, True, False, False, False, False)
            with pytest.raises(DBAPIError):
                connection.execute(text("SELECT token_hash FROM public.machine_session_credentials")).all()
            connection.rollback()

            auth = connection.execute(text("""
                SELECT auth_status, org_id, workspace_id, machine_identity_id, session_id, credential_id
                FROM agency_os_private.authenticate_mcp_session_credential(:id, :digest, 120)
            """), {"id": credential_id, "digest": token_hash}).one()
            assert tuple(auth) == ("ok", *expected, credential_id)
            active = connection.execute(text("""
                SELECT agency_os_private.is_mcp_session_credential_active(
                    :id, :digest, :org, :workspace, :identity, :session
                )
            """), {
                "id": credential_id, "digest": token_hash, "org": expected[0],
                "workspace": expected[1], "identity": expected[2], "session": expected[3],
            }).scalar_one()
            assert active is True
            # The SECURITY DEFINER authentication functions lock the credential,
            # identity, session and execution rows. Release those locks before
            # changing execution state through the separate admin connection.
            connection.commit()

            with Admin() as db:
                db.query(Execution).filter_by(id=f"mcp-exec-{suffix}").update(
                    {"status": ExecutionStatus.paused}
                )
                db.commit()
            paused_active = connection.execute(text("""
                SELECT agency_os_private.is_mcp_session_credential_active(
                    :id, :digest, :org, :workspace, :identity, :session
                )
            """), {
                "id": credential_id, "digest": token_hash, "org": expected[0],
                "workspace": expected[1], "identity": expected[2], "session": expected[3],
            }).scalar_one()
            assert paused_active is False
            paused_auth = connection.execute(text("""
                SELECT * FROM agency_os_private.authenticate_mcp_session_credential(
                    :id, :digest, 120
                )
            """), {"id": credential_id, "digest": token_hash}).all()
            assert paused_auth == []
            with Admin() as db:
                db.query(Execution).filter_by(id=f"mcp-exec-{suffix}").update(
                    {"status": ExecutionStatus.running}
                )
                db.commit()

            invalid = connection.execute(text("""
                SELECT auth_status FROM agency_os_private.authenticate_mcp_session_credential(
                    :id, :digest, 120
                )
            """), {"id": credential_id, "digest": "0" * 64}).first()
            assert invalid is None
            connection.commit()

        with worker_engine.connect() as connection:
            privileges = connection.execute(text("""
                SELECT has_table_privilege(current_user, 'public.machine_session_credentials', 'SELECT'),
                       has_table_privilege(current_user, 'public.machine_session_credentials', 'INSERT'),
                       has_table_privilege(current_user, 'public.machine_session_credentials', 'UPDATE'),
                       has_table_privilege(current_user, 'public.machine_session_credentials', 'DELETE')
            """)).one()
            assert tuple(privileges) == (False, True, False, False)
            worker_function_privileges = connection.execute(text("""
                SELECT
                    has_function_privilege(current_user,
                      'agency_os_private.load_mcp_provider_credential(text)', 'EXECUTE'),
                    has_function_privilege(current_user,
                      'agency_os_private.attach_mcp_provider_credential(text,text,text)', 'EXECUTE'),
                    has_function_privilege(current_user,
                      'agency_os_private.revoke_mcp_session_credential(text,text)', 'EXECUTE'),
                    has_function_privilege(current_user,
                      'agency_os_private.mark_mcp_provider_credential_archived(text,text)', 'EXECUTE'),
                    has_function_privilege(current_user,
                      'agency_os_private.reserve_mcp_vault_credential_slot(text,integer)', 'EXECUTE'),
                    has_function_privilege(current_user,
                      'agency_os_private.claim_mcp_vault_cleanup(text,integer,integer)', 'EXECUTE'),
                    has_function_privilege(current_user,
                      'agency_os_private.complete_mcp_vault_cleanup(text,text,text)', 'EXECUTE'),
                    has_function_privilege(current_user,
                      'agency_os_private.fail_mcp_vault_cleanup(text,text,text,text)', 'EXECUTE')
            """)).one()
            assert tuple(worker_function_privileges) == (True, True, True, True, True, True, True, True)
            assert connection.execute(text("""
                SELECT agency_os_private.reserve_mcp_vault_credential_slot(
                    'vlt_capacity_test', 1
                )
            """)).scalar_one() is False
            assert connection.execute(text("""
                SELECT agency_os_private.reserve_mcp_vault_credential_slot(
                    'vlt_capacity_test', 2
                )
            """)).scalar_one() is True
            connection.commit()

            # Caller-forged tenant GUCs cannot satisfy the execution-bound INSERT policy.
            connection.execute(
                text("SELECT set_config('agency_os.machine_org_id', :org, true)"),
                {"org": expected[0]},
            )
            connection.execute(
                text("SELECT set_config('agency_os.machine_workspace_id', :workspace, true)"),
                {"workspace": expected[1]},
            )
            with pytest.raises(DBAPIError):
                connection.execute(text("""
                    INSERT INTO public.machine_session_credentials (
                        id, org_id, workspace_id, machine_identity_id, session_id,
                        token_hash, token_prefix, credential_version, expires_at,
                        request_count_window, provider_credential_status
                    ) VALUES (
                        :id, :org, :workspace, :identity, :session,
                        :hash, 'aos_ms_forged.', 1, now() + interval '5 minutes',
                        0, 'not_created'
                    )
                """), {
                    "id": str(uuid.uuid4()), "org": expected[0], "workspace": expected[1],
                    "identity": expected[2], "session": expected[3],
                    "hash": hashlib.sha256(f"forged-{suffix}".encode()).hexdigest(),
                })
            connection.rollback()
            # The worker may call the bounded lifecycle functions, but forged
            # tenant GUCs cannot make them act without a live execution capability.
            assert connection.execute(text("""
                SELECT * FROM agency_os_private.load_mcp_provider_credential(:execution_id)
            """), {"execution_id": "f1b2c3d4-e5f6-4789-9012-1234567890ab"}).all() == []
            assert connection.execute(text("""
                SELECT agency_os_private.attach_mcp_provider_credential(
                    :credential_id, 'vlt_test', 'cred_test'
                )
            """), {"credential_id": credential_id}).scalar_one() is False
            assert connection.execute(text("""
                SELECT agency_os_private.revoke_mcp_session_credential(
                    :credential_id, 'TEST_FORGED_CONTEXT'
                )
            """), {"credential_id": credential_id}).scalar_one() is False
            assert connection.execute(text("""
                SELECT agency_os_private.mark_mcp_provider_credential_archived(
                    :credential_id, 'cred_test'
                )
            """), {"credential_id": credential_id}).scalar_one() is False
            connection.rollback()

        with Admin() as db:
            db.query(AgentSession).filter_by(id=expected[3]).update({"status": "cancelled"})
            db.commit()
        with app_engine.connect() as connection:
            active_after_cancel = connection.execute(text("""
                SELECT agency_os_private.is_mcp_session_credential_active(
                    :id, :digest, :org, :workspace, :identity, :session
                )
            """), {
                "id": credential_id, "digest": token_hash, "org": expected[0],
                "workspace": expected[1], "identity": expected[2], "session": expected[3],
            }).scalar_one()
            assert active_after_cancel is False
            connection.commit()
    finally:
        with Admin() as db:
            db.query(MachineSessionCredential).filter_by(id=credential_id).delete(synchronize_session=False)
            db.query(Execution).filter(Execution.id == f"mcp-exec-{suffix}").delete(synchronize_session=False)
            db.query(AgentSession).filter(AgentSession.id == f"mcp-session-{suffix}").delete(synchronize_session=False)
            db.query(MachineIdentity).filter(MachineIdentity.id == f"mcp-mi-{suffix}").delete(synchronize_session=False)
            db.query(Task).filter(Task.id == f"mcp-task-{suffix}").delete(synchronize_session=False)
            db.query(Agent).filter(Agent.id == f"mcp-agent-{suffix}").delete(synchronize_session=False)
            db.query(Workspace).filter(Workspace.id == f"mcp-ws-{suffix}").delete(synchronize_session=False)
            db.query(User).filter(User.id == user.id).delete(synchronize_session=False)
            db.query(Organization).filter(Organization.id == org.id).delete(synchronize_session=False)
            db.commit()
        worker_engine.dispose()
        app_engine.dispose()
        admin_engine.dispose()


def test_service_identity_mcp_credential_uses_narrow_database_capabilities(monkeypatch):
    """Interactive service credentials must not grant app-role table access."""
    from app.machine_identity import authenticate_machine_token, create_agent_session
    from app.mcp_server import authenticate_machine_session, load_mcp_session_context
    from app.session_credentials import (
        authenticate_session_credential,
        issue_session_credential,
        load_active_session_context,
    )

    admin_engine = create_engine(ADMIN_URL, pool_pre_ping=True)
    app_engine = create_engine(APP_URL, pool_pre_ping=True)
    Admin = sessionmaker(bind=admin_engine, expire_on_commit=False)
    App = sessionmaker(bind=app_engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex[:12]
    user = User(email=f"mcp-service-{suffix}@example.test")
    org = Organization(name=f"MCP service boundary {suffix}")
    now = datetime.now(timezone.utc)
    raw_secret = "service-machine-secret-" + uuid.uuid4().hex
    token_hash = hashlib.sha256(raw_secret.encode("utf-8")).hexdigest()
    identity_id = str(uuid.uuid4())
    session_id = str(uuid.uuid4())
    credential_id = None
    try:
        with Admin() as db:
            db.add_all([user, org])
            db.flush()
            workspace = Workspace(
                id=f"mcp-service-ws-{suffix}", org_id=org.id,
                name="MCP service workspace",
            )
            other_workspace = Workspace(
                id=f"mcp-service-other-ws-{suffix}", org_id=org.id,
                name="Separate MCP workspace",
            )
            db.add_all([workspace, other_workspace])
            db.flush()
            identity = MachineIdentity(
                id=identity_id, org_id=org.id, workspace_id=workspace.id,
                name="Claude Code integration", subject_type="service",
                subject_id="claude-code", token_hash=token_hash,
                token_prefix=f"aos_mi_{identity_id}.",
                scopes=["sessions:create", "tools:invoke", "tool:workspace.knowledge.search", "tool:system.health.read"],
                allowed_data_classes=["public"],
                expires_at=now + timedelta(hours=2), created_by_user_id=user.id,
            )
            other_identity_id = str(uuid.uuid4())
            other_identity = MachineIdentity(
                id=other_identity_id, org_id=org.id, workspace_id=other_workspace.id,
                name="Separate workspace integration", subject_type="service",
                subject_id="separate-workspace", token_hash=hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
                token_prefix=f"aos_mi_{other_identity_id}.",
                scopes=["sessions:create", "tools:invoke"],
                allowed_data_classes=["public"],
                expires_at=now + timedelta(hours=2), created_by_user_id=user.id,
            )
            other_session_id = str(uuid.uuid4())
            other_session = AgentSession(
                id=other_session_id, org_id=org.id, workspace_id=other_workspace.id,
                machine_identity_id=other_identity_id, purpose="Separate workspace session",
                data_class="public", status="active", created_at=now, last_seen_at=now,
                expires_at=now + timedelta(minutes=30),
            )
            # Flush parent identities before inserting their scoped sessions;
            # the composite FK is checked by PostgreSQL at each statement.
            db.add_all([identity, other_identity])
            db.flush()
            db.add(other_session)
            db.commit()
            org_id, workspace_id = org.id, workspace.id

        # The SECURITY DEFINER functions must reject direct calls that do not
        # carry the identity context established by a successful bearer check.
        with App() as db:
            set_rls_context(
                db,
                machine_identity_lookup_id=str(uuid.uuid4()),
                machine_org_id=org_id,
                machine_workspace_id=workspace_id,
            )
            rejected_issue = db.execute(text("""
                SELECT agency_os_private.issue_service_mcp_session_credential(
                    :credential_id, :org_id, :workspace_id, :identity_id,
                    :session_id, :token_hash, :token_prefix, :expires_at, :created_at
                )
            """), {
                "credential_id": str(uuid.uuid4()), "org_id": org_id,
                "workspace_id": workspace_id, "identity_id": identity_id,
                "session_id": session_id, "token_hash": hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
                "token_prefix": "aos_ms_synthetic.",
                "expires_at": now + timedelta(minutes=5), "created_at": now,
            }).scalar_one()
            rejected_revoke = db.execute(text("""
                SELECT agency_os_private.revoke_service_mcp_session_credentials(
                    :org_id, :workspace_id, :identity_id, :session_id
                )
            """), {
                "org_id": org_id, "workspace_id": workspace_id,
                "identity_id": identity_id, "session_id": session_id,
            }).scalar_one()
            assert rejected_issue is False
            assert rejected_revoke == -1
            db.rollback()

        with App() as db:
            principal = authenticate_machine_token(
                f"Bearer aos_mi_{identity_id}.{raw_secret}", db
            )
            assert db.info["agency_os_rls_context"]["machine_identity_lookup_id"] == identity_id
            with pytest.raises(HTTPException):
                authenticate_machine_session(
                    db, f"Bearer aos_mi_{identity_id}.{raw_secret}", other_session_id
                )
            db.rollback()

            principal = authenticate_machine_token(
                f"Bearer aos_mi_{identity_id}.{raw_secret}", db
            )
            session = create_agent_session(
                db, principal, purpose="Claude Code integration session",
                data_class="public", ttl_seconds=1800,
            )
            db.commit()
            session_id = session.id

            # Exercise the exact RLS-protected MCP revalidation path under the
            # PostgreSQL API role, not only the SQLite service-client fixture.
            machine_context = authenticate_machine_session(
                db, f"Bearer aos_mi_{identity_id}.{raw_secret}", session_id
            )
            loaded_principal, loaded_session = load_mcp_session_context(db, machine_context)
            assert loaded_principal.identity.id == identity_id
            assert loaded_session.id == session_id
            assert db.info["agency_os_rls_context"]["machine_identity_lookup_id"] == identity_id
            visible_identity_ids = {row[0] for row in db.query(MachineIdentity.id).all()}
            visible_session_ids = {row[0] for row in db.query(AgentSession.id).all()}
            assert visible_identity_ids == {identity_id}
            assert visible_session_ids == {session_id}
            assert other_identity_id not in visible_identity_ids
            assert other_session_id not in visible_session_ids

            issued = issue_session_credential(
                db, principal, session_id=session_id, ttl_seconds=600
            )
            credential_id = issued.credential_id
            db.commit()

            context = authenticate_session_credential(
                db, "Bearer " + issued.token, requests_per_minute=30
            )
            assert context.org_id == org_id
            assert context.workspace_id == workspace_id
            assert context.machine_identity_id == identity_id
            assert context.session_id == session_id
            assert db.info["agency_os_rls_context"]["machine_identity_lookup_id"] == identity_id
            session_principal, active_session = load_active_session_context(db, context)
            assert session_principal.identity.id == identity_id
            assert active_session.id == session_id
            assert {row[0] for row in db.query(MachineIdentity.id).all()} == {identity_id}
            assert {row[0] for row in db.query(AgentSession.id).all()} == {session_id}

            with pytest.raises(DBAPIError):
                db.execute(text("SELECT token_hash FROM public.machine_session_credentials")).all()
            db.rollback()

            # Exercise the actual Streamable HTTP transport with PostgreSQL-backed
            # credential and machine-session authentication. Only the tool effect
            # is stubbed; credential/session validation and revocation are real.
            from contextlib import asynccontextmanager
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
            from app import mcp_server

            invocation_count = 0

            def invoke_stub(_db, _principal, **kwargs):
                nonlocal invocation_count
                invocation_count += 1
                return {"result": {"status": "ok"}}

            monkeypatch.setattr(mcp_server, "invoke_registered_tool", invoke_stub)
            config = SimpleNamespace(
                claude_managed_mcp_enabled=True,
                claude_managed_mcp_enabled_tool_keys="system.health.read",
                claude_managed_mcp_public_base_url="https://mcp.example.test",
                claude_managed_mcp_max_concurrent_requests=2,
                claude_managed_mcp_max_request_body_bytes=65536,
                claude_managed_mcp_requests_per_minute=30,
            )
            server, _mcp_app, wrapped = mcp_server.create_mcp_gateway(
                config=config, session_factory=App
            )

            @asynccontextmanager
            async def lifespan(_app):
                async with server.session_manager.run():
                    yield

            host_app = FastAPI(lifespan=lifespan)
            host_app.mount("/mcp", wrapped)
            machine_bearer = f"Bearer aos_mi_{identity_id}.{raw_secret}"
            with TestClient(host_app, base_url="https://mcp.example.test") as client:
                credential_headers = {
                    "Authorization": "Bearer " + issued.token,
                    "Origin": "https://mcp.example.test",
                    "Accept": "application/json, text/event-stream",
                }
                initialized = client.post(
                    f"/mcp/{session_id}",
                    headers=credential_headers,
                    json={
                        "jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-11-25",
                            "capabilities": {},
                            "clientInfo": {"name": "agency-os-postgres-test", "version": "1"},
                        },
                    },
                )
                assert initialized.status_code == 200
                protocol_headers = {**credential_headers, "MCP-Protocol-Version": "2025-11-25"}
                listed = client.post(
                    f"/mcp/{session_id}",
                    headers=protocol_headers,
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                )
                assert listed.status_code == 200
                assert [item["name"] for item in listed.json()["result"]["tools"]] == ["system.health.read"]
                called = client.post(
                    f"/mcp/{session_id}",
                    headers=protocol_headers,
                    json={
                        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                        "params": {"name": "system.health.read", "arguments": {}},
                    },
                )
                assert called.status_code == 200
                assert called.json()["result"]["content"][0]["text"] == '{"status":"ok"}'

                # Revoke only the short-lived credential while keeping the OS
                # machine identity and AgentSession active.
                principal = authenticate_machine_token(machine_bearer, db)
                assert db.info["agency_os_rls_context"]["machine_identity_lookup_id"] == identity_id
                revoked_count = db.execute(text("""
                    SELECT agency_os_private.revoke_service_mcp_session_credentials(
                        :org_id, :workspace_id, :identity_id, :session_id
                    )
                """), {
                    "org_id": org_id, "workspace_id": workspace_id,
                    "identity_id": identity_id, "session_id": session_id,
                }).scalar_one()
                assert revoked_count == 1
                db.commit()

                revoked_credential_call = client.post(
                    f"/mcp/{session_id}",
                    headers=protocol_headers,
                    json={
                        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                        "params": {"name": "system.health.read", "arguments": {}},
                    },
                )
                assert revoked_credential_call.status_code == 401

                # The service machine bearer remains usable while its exact
                # session is active, even though the short-lived credential is revoked.
                machine_headers = {
                    **protocol_headers,
                    "Authorization": machine_bearer,
                }
                machine_call = client.post(
                    f"/mcp/{session_id}",
                    headers=machine_headers,
                    json={
                        "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                        "params": {"name": "system.health.read", "arguments": {}},
                    },
                )
                assert machine_call.status_code == 200

                # Cancelling the AgentSession must fence the machine bearer on
                # its next HTTP request, not merely on a later helper invocation.
                principal = authenticate_machine_token(machine_bearer, db)
                revoked_session = db.query(AgentSession).filter_by(
                    id=session_id, org_id=org_id, workspace_id=workspace_id,
                    machine_identity_id=identity_id,
                ).with_for_update().one()
                revoked_session.status = "cancelled"
                revoked_session.ended_at = datetime.now(timezone.utc)
                db.commit()
                revoked_machine_call = client.post(
                    f"/mcp/{session_id}",
                    headers=machine_headers,
                    json={
                        "jsonrpc": "2.0", "id": 6, "method": "tools/call",
                        "params": {"name": "system.health.read", "arguments": {}},
                    },
                )
                assert revoked_machine_call.status_code == 401

            assert invocation_count == 2

            # Cached auth contexts from an already-connected MCP transport must
            # also be rejected at the next direct dispatch boundary.
            with pytest.raises(HTTPException):
                load_mcp_session_context(db, machine_context)
            with pytest.raises(HTTPException):
                load_active_session_context(db, context)
            with pytest.raises(HTTPException):
                authenticate_session_credential(db, "Bearer " + issued.token)

        with app_engine.connect() as connection:
            privileges = connection.execute(text("""
                SELECT
                    has_table_privilege(current_user, 'public.machine_session_credentials', 'SELECT'),
                    has_table_privilege(current_user, 'public.machine_session_credentials', 'INSERT'),
                    has_table_privilege(current_user, 'public.machine_session_credentials', 'UPDATE'),
                    has_function_privilege(current_user,
                      'agency_os_private.issue_service_mcp_session_credential(text,text,text,text,text,text,text,timestamptz,timestamptz)', 'EXECUTE'),
                    has_function_privilege(current_user,
                      'agency_os_private.revoke_service_mcp_session_credentials(text,text,text,text)', 'EXECUTE')
            """)).one()
            assert tuple(privileges) == (False, False, False, True, True)

        with Admin() as db:
            credential = db.get(MachineSessionCredential, credential_id)
            assert credential is not None
            assert credential.token_hash == hashlib.sha256(
                issued.token.split(".", 1)[1].encode("utf-8")
            ).hexdigest()
            assert credential.revoked_at is not None
            assert credential.provider_credential_id is None
    finally:
        # audit_events are append-only and retain workspace references by design.
        # The CI PostgreSQL database is disposable; keep this unique synthetic
        # fixture rather than violating the audit retention boundary in cleanup.
        app_engine.dispose()
        admin_engine.dispose()

