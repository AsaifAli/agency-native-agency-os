
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import secrets
import tempfile
from urllib.parse import quote
import hashlib

from fastapi import FastAPI, Depends, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import RedirectResponse
from sqlalchemy.orm import Session
from sqlalchemy import text, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.db import engine, get_db, set_rls_context, verify_postgres_role
from app.rate_limit import RedisRateLimitMiddleware
from app.csrf import CookieCSRFMiddleware
from app.session import EncryptedSessionMiddleware
from app.oidc_auth import configure_oidc, link_provisioned_user, oidc_client, verified_identity
from app.config import settings
from app.workforce_service import initialize_workforce
from app.auth import (
    get_principal,
    require_membership,
    require_workspace_access,
    require_workspace_access_from_context,
    require_role,
    require_founder_authority,
    has_founder_authority,
    Principal,
    issue_access_token,
)
from app.user_identity import get_user_by_email, get_user_by_id
from app.domain_models import Milestone, QAIssue
from app.models import (
    User,
    Workspace,
    Agent,
    Task,
    Artifact,
    Approval,
    AuditEvent,
    Role,
    ApprovalStatus,
    EvaluationRun,
    Execution,
    ExecutionAttempt,
    ProviderChildExecution,
    ExecutionStatus,
    Membership,
    WorkspaceGrant,
)
from app.schemas import (
    WorkspaceCreate,
    WorkspaceOut,
    AgentCreate,
    AgentOut,
    TaskCreate,
    TaskOut,
    ApprovalCreate,
    ApprovalOut,
    ApprovalDecision,
    AuditOut,
    EvaluationCreate,
    EvaluationOut,
    ExecutionCreate,
    ExecutionOut,
)
from app.audit import record_event
from app.browser_sessions import (
    issue_browser_session, authenticate_browser_session, revoke_browser_session,
    rotate_browser_session,
)
from app.log_sanitization import configure_log_redaction
from app.artifact_gateway import inspect_upload, ArtifactValidationError
from app.artifact_storage import build_artifact_storage
from app.artifact_upload_service import (
    persist_uploaded_artifact, ArtifactUploadConflict,
    resolve_artifact_upload_classification,
)
from app.artifact_operations import enqueue_artifact_operation, ArtifactOperationError
from app.artifact_storage import validate_private_object_receipt

configure_log_redaction()
from app.security_models import BrowserSession  # noqa: F401 — register browser session metadata
from app.policy import assert_managed_agents_eligible
from app.action_policy import (
    MANDATORY_APPROVAL_ACTIONS, require_approved_action,
    workspace_access_resource_id,
)
from app.evaluation_service import (
    evaluate as evaluate_pack,
    catalog as evaluation_catalog,
)
from app.evaluation.attestation import verify_evaluation_runner_manifest
from app.red_team_attestation import trusted_runner_keys_from_json
from app.execution_service import (
    create_execution,
    ResourceNotFound,
    ExecutionConflict,
    AgentNotEnabled,
    PolicyViolation,
)


_mcp_server = None
_mcp_subapp = None
_mcp_asgi_app = None
if settings.agency_mcp_enabled or settings.claude_managed_mcp_enabled:
    from app.mcp_server import create_mcp_gateway
    _mcp_server, _mcp_subapp, _mcp_asgi_app = create_mcp_gateway()


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.app_env.lower() == "production":
        if settings.process_role != "api":
            raise RuntimeError("API process must use PROCESS_ROLE=api in production")
        verify_postgres_role(engine, expected_bypassrls=False, require_rls=True, expected_role="agency_os_app")
    if _mcp_server is not None:
        # Mounted Starlette sub-app lifespans do not run automatically.
        # Own the MCP session manager explicitly in the host API lifespan.
        async with _mcp_server.session_manager.run():
            yield
    else:
        yield


app = FastAPI(
    title="Agency OS API", version="0.1.0",
    description="Founder-controlled Agency OS foundation", lifespan=lifespan,
)
if _mcp_asgi_app is not None:
    # Generic OS integration endpoint for founder-provisioned Code, Cowork,
    # and service identities. Keep the Claude-specific path as a compatibility
    # alias; both mounts share the same authentication and Tool Gateway.
    app.mount(
        "/v1/integrations/agency/mcp/sessions",
        _mcp_asgi_app,
        name="agency-mcp",
    )
    app.mount(
        "/v1/integrations/claude/mcp/sessions",
        _mcp_asgi_app,
        name="claude-managed-mcp-compat",
    )

configure_oidc()

app.add_middleware(
    EncryptedSessionMiddleware,
    secret_key=settings.oidc_state_secret or settings.jwt_secret,
    session_cookie=settings.oidc_state_cookie_name,
    max_age=600,
    same_site="lax",
    https_only=settings.app_env.lower() == "production",
)
app.add_middleware(CookieCSRFMiddleware)
app.add_middleware(RedisRateLimitMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin.strip()
        for origin in settings.cors_origins.split(",")
        if origin.strip()
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-CSRF-Token"],
)



@app.get("/v1/auth/login")
async def authentik_login(request: Request):
    client = oidc_client()
    return await client.authorize_redirect(request, settings.oidc_redirect_uri)


@app.get("/v1/auth/callback")
async def authentik_callback(request: Request, db: Session = Depends(get_db)):
    client = oidc_client()
    try:
        token = await client.authorize_access_token(request)
        claims = token.get("userinfo")
        if not claims or claims.get("iss") != settings.oidc_issuer:
            raise HTTPException(401, "Identity issuer validation failed")
        subject, email = verified_identity(dict(claims), settings.oidc_required_acr)
    except HTTPException:
        raise
    except Exception as exc:
        # Do not expose token exchange, state, nonce or provider internals.
        raise HTTPException(401, "Identity provider authentication failed") from exc

    issuer = settings.oidc_issuer
    user = link_provisioned_user(db, issuer, subject, email)
    set_rls_context(db, user_id=user.id)

    memberships = db.query(Membership).filter_by(user_id=user.id).all()
    for membership in memberships:
        record_event(
            db, membership.org_id, user.id, "auth.oidc_login",
            "user", user.id, payload={"provider": "authentik", "method": "oidc"},
        )
    db.commit()
    db.refresh(user)

    csrf_token = secrets.token_urlsafe(32)
    session_token = issue_browser_session(db, user, ttl_seconds=settings.oidc_session_ttl_seconds)
    browser_session = authenticate_browser_session(db, session_token)
    for membership in memberships:
        record_event(
            db, membership.org_id, user.id, "auth.browser_session_created",
            "browser_session", browser_session.id,
            payload={"method": "oidc", "provider": "authentik"},
        )
    db.commit()
    redirect = RedirectResponse(settings.oidc_frontend_url.rstrip("/") + "/", status_code=303)
    secure = settings.app_env.lower() == "production"
    cookie_samesite = "none" if secure else "lax"
    redirect.set_cookie(
        settings.oidc_session_cookie_name, session_token,
        max_age=settings.oidc_session_ttl_seconds, httponly=True,
        secure=secure, samesite=cookie_samesite, path="/",
    )
    redirect.set_cookie(
        settings.oidc_csrf_cookie_name, csrf_token,
        max_age=settings.oidc_session_ttl_seconds, httponly=False,
        secure=secure, samesite=cookie_samesite, path="/",
    )
    request.session.clear()
    return redirect


@app.get("/v1/auth/csrf")
def get_csrf_token(request: Request, response: Response):
    token = request.cookies.get(settings.oidc_csrf_cookie_name)
    if not token:
        token = secrets.token_urlsafe(32)
        secure = settings.app_env.lower() == "production"
        response.set_cookie(
            settings.oidc_csrf_cookie_name, token,
            max_age=settings.oidc_session_ttl_seconds, httponly=False,
            secure=secure, samesite="none" if secure else "lax", path="/",
        )
    response.headers["Cache-Control"] = "no-store"
    return {"csrf_token": token}


@app.post("/v1/auth/logout")
def authentik_logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    token = request.cookies.get(settings.oidc_session_cookie_name)
    if token:
        session = revoke_browser_session(db, token)
        if session is not None:
            set_rls_context(db, user_id=session.user_id)
            memberships = db.query(Membership).filter_by(user_id=session.user_id).all()
            for membership in memberships:
                record_event(
                    db, membership.org_id, session.user_id, "auth.browser_session_revoked",
                    "browser_session", session.id,
                    payload={"reason_code": "USER_LOGOUT"},
                )
            db.commit()
    response.delete_cookie(settings.oidc_session_cookie_name, path="/")
    response.delete_cookie(settings.oidc_csrf_cookie_name, path="/")
    return {"status": "signed_out"}


@app.post("/v1/auth/refresh")
def refresh_browser_session(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    token = request.cookies.get(settings.oidc_session_cookie_name)
    if not token:
        raise HTTPException(401, "Authenticated browser session required")

    old_session, new_session, new_token = rotate_browser_session(
        db, token, ttl_seconds=settings.oidc_session_ttl_seconds
    )
    set_rls_context(db, user_id=old_session.user_id)
    memberships = db.query(Membership).filter_by(user_id=old_session.user_id).all()
    for membership in memberships:
        record_event(
            db, membership.org_id, old_session.user_id, "auth.browser_session_rotated",
            "browser_session", old_session.id,
            payload={"replacement_session_id": new_session.id},
        )
    db.commit()

    secure = settings.app_env.lower() == "production"
    response.set_cookie(
        settings.oidc_session_cookie_name, new_token,
        max_age=settings.oidc_session_ttl_seconds, httponly=True,
        secure=secure, samesite="none" if secure else "lax", path="/",
    )
    # The double-submit CSRF cookie shares the browser-session lifetime. Extend
    # its expiry whenever the authenticated session rotates, without changing
    # the token held in the browser's in-memory request helper.
    csrf_token = request.cookies.get(settings.oidc_csrf_cookie_name)
    if csrf_token:
        response.set_cookie(
            settings.oidc_csrf_cookie_name, csrf_token,
            max_age=settings.oidc_session_ttl_seconds, httponly=False,
            secure=secure, samesite="none" if secure else "lax", path="/",
        )
    response.headers["Cache-Control"] = "no-store"
    return {"status": "refreshed"}


@app.get("/v1/auth/me")
def current_identity(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    memberships = db.query(Membership).filter_by(user_id=p.user.id).all()
    return {
        "user_id": p.user.id,
        "email": p.user.email,
        "display_name": p.user.display_name,
        "memberships": [{"org_id": item.org_id, "role": item.role.value} for item in memberships],
    }


@app.post("/v1/auth/dev-token")
def create_dev_token(email: str, db: Session = Depends(get_db)):
    if not settings.dev_auth_enabled or settings.app_env == "production":
        raise HTTPException(404, "Not found")

    user = get_user_by_email(db, email)
    if user is not None and not user.active:
        user = None

    if not user:
        raise HTTPException(401, "Unknown or inactive user")

    return {
        "access_token": issue_access_token(user.email),
        "token_type": "bearer",
        "expires_in": 1800,
    }


@app.get("/health")
def health(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=503,
            detail="Database unavailable",
        ) from exc

    return {
        "status": "ok",
        "service": "agency-os-api",
        "database": "ok",
    }


def workspace_in_org(db: Session, org_id: str, workspace_id: str):
    return require_workspace_access_from_context(org_id, workspace_id, db)


# ---------------------------------------------------------------------------

@app.post("/v1/orgs/{org_id}/workforce/bootstrap")
def bootstrap_workforce(org_id: str, workspace_id: str,
                        db: Session = Depends(get_db),
                        p: Principal = Depends(get_principal)):
    require_membership(org_id, p, db)
    require_founder_authority(db, org_id, p.user.id)
    workspace_in_org(db, org_id, workspace_id)
    try:
        result = initialize_workforce(db, org_id=org_id, workspace_id=workspace_id)
        record_event(db, org_id, p.user.id, "workforce.initialized", "workforce",
                     workspace_id, workspace_id, result)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise



# Workspaces
# ---------------------------------------------------------------------------

@app.get(
    "/v1/orgs/{org_id}/workspaces",
    response_model=list[WorkspaceOut],
)
def list_workspaces(
    org_id: str,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    require_membership(org_id, p, db)

    return (
        db.query(Workspace)
        .join(
            WorkspaceGrant,
            (WorkspaceGrant.org_id == Workspace.org_id)
            & (WorkspaceGrant.workspace_id == Workspace.id),
        )
        .filter(
            Workspace.org_id == org_id,
            WorkspaceGrant.org_id == org_id,
            WorkspaceGrant.user_id == p.user.id,
            WorkspaceGrant.revoked_at.is_(None),
        )
        .order_by(Workspace.created_at.asc(), Workspace.id.asc())
        .all()
    )


@app.post(
    "/v1/orgs/{org_id}/workspaces",
    response_model=WorkspaceOut,
    status_code=201,
)
def create_workspace(
    org_id: str,
    body: WorkspaceCreate,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    role = require_membership(org_id, p, db)
    require_role(role, {Role.owner, Role.admin})

    workspace = Workspace(
        org_id=org_id,
        name=body.name,
        created_by=p.user.id,
    )

    db.add(workspace)
    db.flush()
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            text("SELECT agency_os_private.grant_workspace_access(:org_id, :workspace_id, :user_id, :actor_id)"),
            {"org_id": org_id, "workspace_id": workspace.id,
             "user_id": p.user.id, "actor_id": p.user.id},
        )
    else:
        grant = WorkspaceGrant(
            org_id=org_id, workspace_id=workspace.id, user_id=p.user.id,
            granted_by=p.user.id,
        )
        db.add(grant)
        db.flush()
        record_event(
            db, org_id, p.user.id, "workspace.access_granted",
            "workspace_grant", grant.id, workspace.id,
            {"user_id": p.user.id},
        )

    record_event(
        db,
        org_id,
        p.user.id,
        "workspace.created",
        "workspace",
        workspace.id,
        workspace.id,
    )

    db.commit()
    db.refresh(workspace)

    return workspace


@app.post("/v1/orgs/{org_id}/workspaces/{workspace_id}/grants")
def create_workspace_grant(
    org_id: str, workspace_id: str, user_id: str, approval_id: str,
    db: Session = Depends(get_db), p: Principal = Depends(get_principal),
):
    require_membership(org_id, p, db)
    require_founder_authority(db, org_id, p.user.id)
    if db.get_bind().dialect.name != "postgresql":
        workspace = db.query(Workspace).filter_by(org_id=org_id, id=workspace_id).first()
        if workspace is None:
            raise HTTPException(404, "Workspace not found")
    target = get_user_by_id(db, user_id)
    if target is not None and not target.active:
        target = None
    if target is None or not db.query(Membership.id).filter_by(
        org_id=org_id, user_id=user_id
    ).first():
        raise HTTPException(404, "Active organization member not found")
    require_approved_action(
        db, approval_id=approval_id, org_id=org_id,
        workspace_id=workspace_id, action_type="security.permission.change",
        resource_id=workspace_access_resource_id(workspace_id, user_id, "grant"),
        actor_user_id=p.user.id,
        expected_request_payload={"operation": "grant", "user_id": user_id},
    )
    try:
        if db.get_bind().dialect.name == "postgresql":
            grant_id = db.execute(
                text("SELECT agency_os_private.grant_workspace_access(:org_id, :workspace_id, :user_id, :actor_id)"),
                {"org_id": org_id, "workspace_id": workspace_id,
                 "user_id": user_id, "actor_id": p.user.id},
            ).scalar_one()
        else:
            existing = db.query(WorkspaceGrant).filter_by(
                org_id=org_id, workspace_id=workspace_id, user_id=user_id,
                revoked_at=None,
            ).first()
            if existing:
                grant_id = existing.id
            else:
                grant = WorkspaceGrant(
                    org_id=org_id, workspace_id=workspace_id, user_id=user_id,
                    granted_by=p.user.id,
                )
                db.add(grant)
                db.flush()
                grant_id = grant.id
                record_event(db, org_id, p.user.id, "workspace.access_granted",
                             "workspace_grant", grant.id, workspace_id,
                             {"user_id": user_id})
        db.commit()
        return {"workspace_id": workspace_id, "user_id": user_id,
                "grant_id": grant_id, "status": "active"}
    except Exception:
        db.rollback()
        raise


@app.delete("/v1/orgs/{org_id}/workspaces/{workspace_id}/grants/{user_id}")
def revoke_workspace_grant(
    org_id: str, workspace_id: str, user_id: str, approval_id: str,
    db: Session = Depends(get_db), p: Principal = Depends(get_principal),
):
    require_membership(org_id, p, db)
    require_founder_authority(db, org_id, p.user.id)
    if db.get_bind().dialect.name != "postgresql":
        workspace = db.query(Workspace).filter_by(org_id=org_id, id=workspace_id).first()
        if workspace is None:
            raise HTTPException(404, "Workspace not found")
    require_approved_action(
        db, approval_id=approval_id, org_id=org_id,
        workspace_id=workspace_id, action_type="security.permission.change",
        resource_id=workspace_access_resource_id(workspace_id, user_id, "revoke"),
        actor_user_id=p.user.id,
        expected_request_payload={"operation": "revoke", "user_id": user_id},
    )
    try:
        if db.get_bind().dialect.name == "postgresql":
            revoked = db.execute(
                text("SELECT agency_os_private.revoke_workspace_access(:org_id, :workspace_id, :user_id, :actor_id)"),
                {"org_id": org_id, "workspace_id": workspace_id,
                 "user_id": user_id, "actor_id": p.user.id},
            ).scalar_one()
        else:
            grant = db.query(WorkspaceGrant).filter_by(
                org_id=org_id, workspace_id=workspace_id, user_id=user_id,
                revoked_at=None,
            ).with_for_update().first()
            revoked = grant is not None
            if grant is not None:
                grant.revoked_at = datetime.now(timezone.utc)
                record_event(db, org_id, p.user.id, "workspace.access_revoked",
                             "workspace_grant", grant.id, workspace_id,
                             {"user_id": user_id})
        if not revoked:
            # A no-op must not burn the one-time approval or leave a consumption event.
            db.rollback()
            return {"workspace_id": workspace_id, "user_id": user_id, "status": "not_active"}
        db.commit()
        return {"workspace_id": workspace_id, "user_id": user_id, "status": "revoked"}
    except Exception:
        db.rollback()
        raise


# ---------------------------------------------------------------------------
# Agents
# ---------------------------------------------------------------------------

@app.get(
    "/v1/orgs/{org_id}/agents",
    response_model=list[AgentOut],
)
def list_agents(
    org_id: str,
    workspace_id: str,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    require_membership(org_id, p, db)
    workspace_in_org(db, org_id, workspace_id)

    return (
        db.query(Agent)
        .filter_by(
            org_id=org_id,
            workspace_id=workspace_id,
        )
        .all()
    )


@app.post(
    "/v1/orgs/{org_id}/agents",
    response_model=AgentOut,
    status_code=201,
)
def create_agent(
    org_id: str,
    body: AgentCreate,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    role = require_membership(org_id, p, db)
    require_role(role, {Role.owner, Role.admin, Role.operator})

    workspace_in_org(db, org_id, body.workspace_id)

    if body.runtime == "claude_managed_agents":
        assert_managed_agents_eligible(
            body.data_class,
            client_authorized=False,
        )

    agent = Agent(
        org_id=org_id,
        workspace_id=body.workspace_id,
        name=body.name,
        department=body.department,
        instructions=body.instructions,
        runtime=body.runtime,
        data_class=body.data_class,
        enabled=False,
    )

    db.add(agent)
    db.flush()

    record_event(
        db,
        org_id,
        p.user.id,
        "agent.created",
        "agent",
        agent.id,
        body.workspace_id,
        {
            "runtime": body.runtime,
            "data_class": body.data_class.value,
        },
    )

    db.commit()
    db.refresh(agent)

    return agent


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------

@app.get(
    "/v1/orgs/{org_id}/tasks",
    response_model=list[TaskOut],
)
def list_tasks(
    org_id: str,
    workspace_id: str,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    require_membership(org_id, p, db)
    workspace_in_org(db, org_id, workspace_id)

    return (
        db.query(Task)
        .filter_by(
            org_id=org_id,
            workspace_id=workspace_id,
        )
        .all()
    )


@app.post(
    "/v1/orgs/{org_id}/tasks",
    response_model=TaskOut,
    status_code=201,
)
def create_task(
    org_id: str,
    body: TaskCreate,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    role = require_membership(org_id, p, db)
    require_role(role, {Role.owner, Role.admin, Role.operator})

    workspace_in_org(db, org_id, body.workspace_id)

    milestone = None
    if body.milestone_id:
        milestone = db.query(Milestone).filter_by(
            id=body.milestone_id,
            org_id=org_id,
            workspace_id=body.workspace_id,
        ).first()
        if milestone is None:
            raise HTTPException(404, "Milestone not found in this workspace")

    task = Task(
        org_id=org_id,
        workspace_id=body.workspace_id,
        milestone_id=milestone.id if milestone else None,
        title=body.title,
        description=body.description,
        created_by=p.user.id,
    )

    db.add(task)
    db.flush()

    record_event(
        db,
        org_id,
        p.user.id,
        "task.created",
        "task",
        task.id,
        body.workspace_id,
    )

    db.commit()
    db.refresh(task)

    return task


# ---------------------------------------------------------------------------
# Executions
# ---------------------------------------------------------------------------

@app.post(
    "/v1/orgs/{org_id}/executions",
    response_model=ExecutionOut,
    status_code=201,
)
def create_execution_endpoint(
    org_id: str,
    body: ExecutionCreate,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    role = require_membership(org_id, p, db)
    require_role(role, {Role.owner, Role.admin, Role.operator})
    workspace_in_org(db, org_id, body.workspace_id)

    try:
        execution = create_execution(
            db,
            org_id=org_id,
            workspace_id=body.workspace_id,
            task_id=body.task_id,
            agent_id=body.agent_id,
            client_runtime_authorization_id=body.client_runtime_authorization_id,
            requested_by=p.user.id,
            idempotency_key=body.idempotency_key,
            max_attempts=body.max_attempts,
            provider_outcome=body.provider_outcome.model_dump() if body.provider_outcome is not None else None,
            sandbox_code=body.sandbox_code,
        )

        db.commit()
        db.refresh(execution)

        return execution

    except ResourceNotFound as exc:
        db.rollback()
        raise HTTPException(404, str(exc)) from exc

    except AgentNotEnabled as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc

    except ExecutionConflict as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc

    except PolicyViolation as exc:
        db.rollback()
        raise HTTPException(403, str(exc)) from exc

    except Exception:
        db.rollback()
        raise



@app.get(
    "/v1/orgs/{org_id}/executions",
    response_model=list[ExecutionOut],
)
def list_executions(
    org_id: str,
    workspace_id: str,
    status: str | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    """List durable executions inside one authorized workspace."""
    role = require_membership(org_id, p, db)
    require_role(role, {Role.owner, Role.admin, Role.operator, Role.reviewer})
    workspace_in_org(db, org_id, workspace_id)

    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise HTTPException(422, "limit must be an integer between 1 and 500")

    query = db.query(Execution).filter_by(
        org_id=org_id,
        workspace_id=workspace_id,
    )
    if status:
        allowed = {item.value for item in ExecutionStatus}
        if status not in allowed:
            raise HTTPException(422, "Unsupported execution status")
        query = query.filter(Execution.status == ExecutionStatus(status))

    return (
        query.order_by(Execution.created_at.desc(), Execution.id.desc())
        .limit(limit)
        .all()
    )


@app.get(
    "/v1/orgs/{org_id}/executions/{execution_id}/provider-children",
)
def list_provider_child_executions(
    org_id: str,
    execution_id: str,
    workspace_id: str,
    limit: int = 100,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    """Return minimized provider child-thread lifecycle projections for one execution."""
    role = require_membership(org_id, p, db)
    require_role(role, {Role.owner, Role.admin, Role.operator, Role.reviewer})
    workspace_in_org(db, org_id, workspace_id)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise HTTPException(422, "limit must be an integer between 1 and 500")

    execution = db.query(Execution).filter_by(
        id=execution_id,
        org_id=org_id,
        workspace_id=workspace_id,
    ).first()
    if execution is None:
        raise HTTPException(404, "Execution not found")

    children = (
        db.query(ProviderChildExecution)
        .filter_by(
            org_id=org_id,
            workspace_id=workspace_id,
            parent_execution_id=execution_id,
        )
        .order_by(ProviderChildExecution.created_at.asc(), ProviderChildExecution.id.asc())
        .limit(limit)
        .all()
    )
    return [
        {
            "id": child.id,
            "parent_execution_id": child.parent_execution_id,
            "provider_session_id": child.provider_session_id,
            "provider_thread_id": child.provider_thread_id,
            "provider_agent_name": child.provider_agent_name,
            "os_agent_id": child.os_agent_id,
            "os_agent_version_id": child.os_agent_version_id,
            "status": child.status,
            "first_provider_event_id": child.first_provider_event_id,
            "last_provider_event_id": child.last_provider_event_id,
            "last_provider_event_type": child.last_provider_event_type,
            "started_at": child.started_at,
            "finished_at": child.finished_at,
            "created_at": child.created_at,
            "updated_at": child.updated_at,
        }
        for child in children
    ]


@app.get(
    "/v1/orgs/{org_id}/executions/{execution_id}/trace",
    response_model=list[AuditOut],
)
def get_execution_trace(
    org_id: str,
    execution_id: str,
    workspace_id: str,
    limit: int = 250,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    """Return the append-only lifecycle audit events for one scoped execution."""
    role = require_membership(org_id, p, db)
    require_role(role, {Role.owner, Role.admin, Role.operator, Role.reviewer})
    workspace_in_org(db, org_id, workspace_id)

    if not 1 <= limit <= 1000:
        raise HTTPException(422, "limit must be between 1 and 1000")

    execution = db.query(Execution).filter_by(
        id=execution_id,
        org_id=org_id,
        workspace_id=workspace_id,
    ).first()
    if execution is None:
        raise HTTPException(404, "Execution not found")

    attempt_ids = [
        row.id for row in db.query(ExecutionAttempt.id).filter_by(
            execution_id=execution.id
        ).all()
    ]
    event_scope = (
        (AuditEvent.resource_type == "execution")
        & (AuditEvent.resource_id == execution.id)
    )
    if attempt_ids:
        event_scope = or_(
            event_scope,
            (AuditEvent.resource_type == "execution_attempt")
            & AuditEvent.resource_id.in_(attempt_ids),
        )

    return (
        db.query(AuditEvent)
        .filter(
            AuditEvent.org_id == org_id,
            AuditEvent.workspace_id == workspace_id,
            event_scope,
        )
        .order_by(AuditEvent.created_at.asc(), AuditEvent.id.asc())
        .limit(limit)
        .all()
    )

# ---------------------------------------------------------------------------
# Approvals
# ---------------------------------------------------------------------------

@app.get(
    "/v1/orgs/{org_id}/approvals",
    response_model=list[ApprovalOut],
)
def list_approvals(
    org_id: str,
    workspace_id: str,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    role = require_membership(org_id, p, db)
    if role not in {Role.owner, Role.admin, Role.operator, Role.reviewer} and not has_founder_authority(
        db, org_id, p.user.id
    ):
        raise HTTPException(403, "Insufficient permission to view approval requests")

    workspace_in_org(db, org_id, workspace_id)
    query = db.query(Approval).filter_by(org_id=org_id, workspace_id=workspace_id)

    return (
        query
        .order_by(Approval.created_at.desc())
        .limit(500)
        .all()
    )


@app.post(
    "/v1/orgs/{org_id}/approvals",
    response_model=ApprovalOut,
    status_code=201,
)
def create_approval(
    org_id: str,
    body: ApprovalCreate,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    role = require_membership(org_id, p, db)
    if role not in {Role.owner, Role.admin, Role.operator} and not has_founder_authority(
        db, org_id, p.user.id
    ):
        raise HTTPException(403, "Insufficient permission to request approval")

    if body.action_type not in MANDATORY_APPROVAL_ACTIONS:
        raise HTTPException(
            400,
            "Action type is not in the mandatory approval policy registry",
        )

    workspace_in_org(db, org_id, body.workspace_id)

    existing = db.query(Approval).filter_by(
        org_id=org_id,
        idempotency_key=body.idempotency_key,
    ).first()

    if existing:
        if (
            existing.action_type != body.action_type
            or existing.resource_id != body.resource_id
            or existing.workspace_id != body.workspace_id
        ):
            raise HTTPException(
                409,
                "Idempotency key was already used for a different approval request",
            )

        return existing

    approval = Approval(
        org_id=org_id,
        workspace_id=body.workspace_id,
        action_type=body.action_type,
        resource_id=body.resource_id,
        idempotency_key=body.idempotency_key,
        request_payload=body.request_payload,
        requested_by=p.user.id,
    )

    db.add(approval)
    db.flush()

    record_event(
        db,
        org_id,
        p.user.id,
        "approval.requested",
        "approval",
        approval.id,
        body.workspace_id,
        {
            "action_type": body.action_type,
            "resource_id": body.resource_id,
        },
    )

    db.commit()
    db.refresh(approval)

    return approval


@app.post(
    "/v1/orgs/{org_id}/approvals/{approval_id}/decision",
)
def decide_approval(
    org_id: str,
    approval_id: str,
    body: ApprovalDecision,
    workspace_id: str,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    # Membership proves organization access; founder authority is a separate grant.
    require_membership(org_id, p, db)
    require_founder_authority(db, org_id, p.user.id)
    workspace_in_org(db, org_id, workspace_id)

    if body.decision == ApprovalStatus.pending:
        raise HTTPException(
            400,
            "Decision must be approved or rejected",
        )

    approval = (
        db.query(Approval)
        .filter_by(
            id=approval_id,
            org_id=org_id,
            workspace_id=workspace_id,
        )
        .with_for_update()
        .first()
    )

    if not approval:
        raise HTTPException(404, "Approval not found")

    if approval.status != ApprovalStatus.pending:
        raise HTTPException(409, "Approval already decided")

    approval.status = body.decision
    approval.decided_by = p.user.id
    approval.decision_note = body.note
    approval.decided_at = datetime.now(timezone.utc)

    record_event(
        db,
        org_id,
        p.user.id,
        "approval.decided",
        "approval",
        approval.id,
        approval.workspace_id,
        {
            "decision": body.decision.value,
            "founder_authority": True,
        },
    )

    db.commit()

    return {
        "id": approval.id,
        "status": approval.status.value,
    }


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------

@app.get(
    "/v1/orgs/{org_id}/audit",
    response_model=list[AuditOut],
)
def list_audit(
    org_id: str,
    workspace_id: str,
    limit: int = 100,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    role = require_membership(org_id, p, db)
    require_workspace_access(org_id, workspace_id, p, db)
    if not has_founder_authority(db, org_id, p.user.id):
        require_role(role, {Role.owner, Role.admin, Role.reviewer})

    return (
        db.query(AuditEvent)
        .filter_by(org_id=org_id, workspace_id=workspace_id)
        .order_by(AuditEvent.created_at.desc())
        .limit(min(limit, 500))
        .all()
    )


# ---------------------------------------------------------------------------
# Evaluation Harness integration
# ---------------------------------------------------------------------------

@app.get("/v1/evaluations/packs")
def list_evaluation_packs(
    org_id: str,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    require_membership(org_id, p, db)

    return {
        "packs": evaluation_catalog(),
    }


@app.post(
    "/v1/orgs/{org_id}/evaluations",
    response_model=EvaluationOut,
    status_code=201,
)
def create_evaluation(
    org_id: str,
    body: EvaluationCreate,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    role = require_membership(org_id, p, db)
    require_role(
        role,
        {Role.owner, Role.admin, Role.operator, Role.reviewer},
    )

    workspace_in_org(db, org_id, body.workspace_id)

    task = None
    if body.task_id:
        task = db.query(Task).filter_by(
            id=body.task_id,
            org_id=org_id,
            workspace_id=body.workspace_id,
        ).first()

        if not task:
            raise HTTPException(404, "Task not found")

    expected = dict(body.expected)
    actual = dict(body.actual)
    if str(body.pack_name).strip().lower() == "completion_verification":
        if task is None:
            raise HTTPException(422, "completion_verification requires a workspace-scoped task_id")

        # The evaluator must not accept caller-authored claims for facts the OS
        # can resolve authoritatively. Acceptance-check assertions remain
        # reviewer-supplied and therefore the run stays self_reported.
        required_artifact_ids = expected.get("required_artifact_ids", [])
        if (
            not isinstance(required_artifact_ids, list)
            or len(required_artifact_ids) > 100
            or any(not isinstance(item, str) or not item.strip() or len(item) > 160
                   for item in required_artifact_ids)
            or len(set(required_artifact_ids)) != len(required_artifact_ids)
        ):
            raise HTTPException(422, "required_artifact_ids must contain at most 100 unique artifact IDs")
        expected["workspace_id"] = body.workspace_id
        actual["task_status"] = task.status
        completed_at = task.completed_at
        if completed_at is not None:
            # SQLite does not preserve timezone metadata for DateTime(timezone=True).
            # Treat its naive value as UTC; PostgreSQL values are normalized to UTC.
            completed_at = (
                completed_at.replace(tzinfo=timezone.utc)
                if completed_at.tzinfo is None
                else completed_at.astimezone(timezone.utc)
            )
        actual["task_completed_at"] = completed_at.isoformat() if completed_at is not None else None
        actual["active_execution_count"] = (
            db.query(Execution.id)
            .filter(
                Execution.org_id == org_id,
                Execution.workspace_id == body.workspace_id,
                Execution.task_id == task.id,
                Execution.status.in_([
                    ExecutionStatus.queued,
                    ExecutionStatus.claimed,
                    ExecutionStatus.running,
                    ExecutionStatus.retry_wait,
                    ExecutionStatus.paused,
                ]),
            )
            .count()
        )
        actual["blockers"] = [
            issue_id for (issue_id,) in (
                db.query(QAIssue.id)
                .filter(
                    QAIssue.org_id == org_id,
                    QAIssue.workspace_id == body.workspace_id,
                    QAIssue.task_id == task.id,
                    QAIssue.status != "closed",
                )
                .limit(100)
                .all()
            )
        ]
        artifacts = []
        if required_artifact_ids:
            artifacts = (
                db.query(Artifact)
                .filter(
                    Artifact.id.in_(required_artifact_ids),
                    Artifact.org_id == org_id,
                    Artifact.workspace_id == body.workspace_id,
                    Artifact.scope_type == "workspace",
                    Artifact.scope_id == body.workspace_id,
                    Artifact.status == "available",
                    Artifact.scan_result == "clean",
                    Artifact.sha256.is_not(None),
                    Artifact.scanner_sha256 == Artifact.sha256,
                    Artifact.byte_size > 0,
                    Artifact.scanner_byte_size == Artifact.byte_size,
                    Artifact.object_version.is_not(None),
                )
                .all()
            )
        actual["artifact_receipts"] = [
            {
                "artifact_id": artifact.id,
                "workspace_id": artifact.workspace_id,
                "sha256": artifact.sha256,
                "disposition": "attached",
            }
            for artifact in artifacts
        ]

    try:
        result = evaluate_pack(
            body.pack_name,
            expected,
            actual,
        )
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc

    runner_manifest = None
    evidence_trust = "self_reported"
    run_id = None
    if body.runner_manifest is not None:
        if str(body.pack_name).strip().lower() == "completion_verification":
            raise HTTPException(422, "OS-enriched completion verification cannot be signed by a caller-supplied runner manifest")
        manifest = body.runner_manifest.model_dump(mode="python")
        run_id = str(manifest["run_id"])
        trusted_keys = trusted_runner_keys_from_json(settings.evaluation_trusted_runner_keys_json)
        if not trusted_keys:
            raise HTTPException(503, "No trusted Evaluation Harness runner is configured")
        if not verify_evaluation_runner_manifest(
            manifest, org_id=org_id, workspace_id=body.workspace_id,
            pack_name=result["pack_name"], expected=dict(body.expected),
            actual=dict(body.actual), result=result, trusted_runner_keys=trusted_keys,
        ):
            raise HTTPException(422, "Evaluation runner attestation is invalid or does not match this evidence")
        signed_payload = manifest["attestation"].get("payload", {})
        runner_manifest = {
            "run_id": run_id, "commit_sha": manifest["commit_sha"],
            "environment": manifest["environment"], "data_class": manifest["data_class"],
            "suite_revision": manifest["suite_revision"], "dataset_revision": manifest["dataset_revision"],
            "runner_id": signed_payload.get("runner_id"), "key_id": signed_payload.get("key_id"),
            "started_at": manifest["started_at"].isoformat(), "finished_at": manifest["finished_at"].isoformat(),
            "evidence_references": manifest["evidence_references"], "attestation": manifest["attestation"],
        }
        evidence_trust = "trusted_runner"
        if db.query(EvaluationRun.id).filter_by(id=run_id).first():
            raise HTTPException(409, "Evaluation run ID has already been used")

    run_fields = {
        "org_id": org_id, "workspace_id": body.workspace_id, "task_id": body.task_id,
        "pack_name": result["pack_name"], "score": result["score"], "passed": result["passed"],
        "metrics": result["metrics"], "gate_results": result["gate_results"],
        "evidence_trust": evidence_trust, "runner_manifest": runner_manifest,
        "created_by": p.user.id,
    }
    if run_id is not None:
        run_fields["id"] = run_id
    run = EvaluationRun(**run_fields)

    db.add(run)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        if run_id is not None:
            raise HTTPException(409, "Evaluation run ID has already been used") from exc
        raise

    record_event(
        db,
        org_id,
        p.user.id,
        "evaluation.completed",
        "evaluation",
        run.id,
        body.workspace_id,
        {
            "pack": run.pack_name,
            "score": run.score,
            "passed": run.passed,
            "evidence_trust": run.evidence_trust,
            "runner_id": runner_manifest.get("runner_id") if runner_manifest else None,
            "commit_sha": runner_manifest.get("commit_sha") if runner_manifest else None,
        },
    )

    db.commit()
    db.refresh(run)

    return run


@app.get(
    "/v1/orgs/{org_id}/evaluations",
    response_model=list[EvaluationOut],
)
def list_evaluations(
    org_id: str,
    workspace_id: str,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    role = require_membership(org_id, p, db)
    require_role(
        role,
        {Role.owner, Role.admin, Role.operator, Role.reviewer},
    )

    workspace_in_org(db, org_id, workspace_id)

    return (
        db.query(EvaluationRun)
        .filter_by(
            org_id=org_id,
            workspace_id=workspace_id,
        )
        .order_by(EvaluationRun.created_at.desc())
        .limit(500)
        .all()
    )


# Workspace-authorized durable execution controls.
from app.execution_control_routes import router as execution_control_router
app.include_router(execution_control_router)

# Revenue and Delivery API module installed by Agency OS bundle.
from app.domain_routes import router as revenue_delivery_router
app.include_router(revenue_delivery_router)

# Telephony record APIs (provider execution remains disabled until configured).
from app.telephony.routes import router as telephony_router
app.include_router(telephony_router)

# Signed Anthropic Managed Agents webhook wake-ups.
from app.integrations.managed_agent_webhooks import router as managed_agent_webhook_router
app.include_router(managed_agent_webhook_router)

# Website-to-OS signed lead intake.
from app.website_intake_routes import router as website_intake_router
app.include_router(website_intake_router)

# Governed workforce hierarchy, capabilities and delegation.
from app.workforce_routes import router as workforce_router
app.include_router(workforce_router)

# Immutable, founder-approved workspace Agent configuration versions.
from app.agent_registry_routes import router as agent_registry_router
app.include_router(agent_registry_router)

# Curated Agent Skills catalog (read-only; no runtime grants).
from app.skills_routes import router as skills_router
app.include_router(skills_router)

# Lightweight service playbooks, scope control, time and project cost operations.
from app.operations_routes import router as operations_router
app.include_router(operations_router)

# Workspace-governed knowledge, source-linked business drafts and founder snapshots.
from app.private_ops_routes import router as private_ops_router
app.include_router(private_ops_router)


# Governed outbound email preparation, approval and suppression (no provider sends).
from app.outreach.routes import router as outreach_router
from app.outreach.provider_webhooks import router as outreach_provider_webhook_router
app.include_router(outreach_router)
app.include_router(outreach_provider_webhook_router)


# Founder-governed machine identities and bounded agent sessions.
from app.security_routes import router as machine_security_router
app.include_router(machine_security_router)


# Machine-to-OS tool gateway; only code-registered adapters can execute.
from app.tool_gateway_routes import router as machine_tool_gateway_router
app.include_router(machine_tool_gateway_router)


# Founder-reviewed agent research drafts; CRM promotion remains an explicit human action.
from app.revenue_research_routes import router as revenue_research_router
from app.outbox_observability_routes import router as outbox_observability_router
app.include_router(revenue_research_router)
app.include_router(outbox_observability_router)

# Governed Red Team assessment authorization and persistence.
from app.red_team_routes import router as red_team_router
app.include_router(red_team_router)


# Workspace-scoped QA defect lifecycle and audit-backed retesting.
from app.qa_routes import router as qa_router
app.include_router(qa_router)


# Founder-only durable operational alert lifecycle controls.
from app.operational_alert_routes import router as operational_alert_router
app.include_router(operational_alert_router)


# Founder-governed Claude provider spend controls and monthly accounting summary.
from app.provider_spend_routes import router as provider_spend_router
app.include_router(provider_spend_router)


# Workspace-scoped append-only Delivery requirement traceability.
from app.requirement_routes import router as requirement_router
app.include_router(requirement_router)


@app.post("/v1/orgs/{org_id}/workspaces/{workspace_id}/artifacts", status_code=202)
async def upload_workspace_artifact(
    org_id: str,
    workspace_id: str,
    request: Request,
    filename: str,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    """Accept a bounded raw-byte upload and enqueue an exact-version malware scan.

    Send the file bytes as the request body, with Content-Type, filename query
    parameter, and Idempotency-Key header. Classification is server-assigned:
    only synthetic uploads are admitted in development/test. Staging and
    production remain blocked pending trusted workspace/client classification.
    The object remains quarantined until an exact-version clean scan is recorded.
    """
    require_membership(org_id, p, db)
    require_workspace_access(org_id, workspace_id, p, db)
    try:
        classification = resolve_artifact_upload_classification(app_env=settings.app_env)
    except ArtifactUploadConflict as exc:
        raise HTTPException(503, str(exc)) from None
    if not settings.artifact_s3_enabled or not settings.artifact_clamav_enabled:
        raise HTTPException(503, "Private artifact storage and malware scanning must be configured")
    if request.headers.get("content-encoding", "identity").lower() != "identity":
        raise HTTPException(415, "Compressed request bodies are not accepted")
    request_key = request.headers.get("idempotency-key", "")
    if not request_key:
        raise HTTPException(400, "Idempotency-Key header is required")
    max_bytes = min(settings.artifact_upload_max_bytes, settings.artifact_clamav_max_bytes)
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_size = int(content_length)
        except (TypeError, ValueError):
            raise HTTPException(400, "Content-Length is invalid") from None
        if declared_size < 1 or declared_size > max_bytes:
            raise HTTPException(413, "Artifact exceeds the configured upload size limit")

    try:
        with tempfile.SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b") as spool:
            total = 0
            async for chunk in request.stream():
                if not isinstance(chunk, bytes):
                    raise HTTPException(400, "Upload stream is invalid")
                total += len(chunk)
                if total > max_bytes:
                    raise HTTPException(413, "Artifact exceeds the configured upload size limit")
                spool.write(chunk)
            spool.seek(0)
            upload = inspect_upload(
                chunks=iter(lambda: spool.read(64 * 1024), b""),
                filename=filename,
                declared_media_type=request.headers.get("content-type", ""),
                max_bytes=max_bytes,
            )
    except ArtifactValidationError as exc:
        raise HTTPException(422, str(exc)) from None

    storage = build_artifact_storage(settings)
    if storage is None:
        raise HTTPException(503, "Private artifact storage is unavailable")
    try:
        artifact = persist_uploaded_artifact(
            db,
            org_id=org_id,
            workspace_id=workspace_id,
            actor_user_id=p.user.id,
            classification=classification,
            request_key=request_key,
            upload=upload,
            storage=storage,
        )
    except ArtifactUploadConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except Exception:
        db.rollback()
        raise HTTPException(503, "Artifact upload could not be committed safely") from None
    return {
        "artifact_id": artifact.id,
        "workspace_id": artifact.workspace_id,
        "status": artifact.status,
        "version": artifact.version,
        "media_type": artifact.media_type,
        "byte_size": artifact.byte_size,
        "sha256": artifact.sha256,
        "message": "Artifact is quarantined pending an exact-version malware scan",
    }


@app.get("/v1/orgs/{org_id}/workspaces/{workspace_id}/artifacts/{artifact_id}/download")
def download_workspace_artifact(
    org_id: str,
    workspace_id: str,
    artifact_id: str,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    """Download only an available artifact whose clean verdict matches exact bytes."""
    require_membership(org_id, p, db)
    require_workspace_access(org_id, workspace_id, p, db)
    artifact = db.query(Artifact).filter_by(
        id=artifact_id, org_id=org_id, workspace_id=workspace_id,
        scope_type="workspace", scope_id=workspace_id,
    ).one_or_none()
    if artifact is None:
        raise HTTPException(404, "Artifact not found")
    if (
        artifact.status != "available"
        or artifact.scan_result != "clean"
        or artifact.object_version is None
        or artifact.sha256 is None
        or artifact.scanner_sha256 != artifact.sha256
        or artifact.scanner_byte_size != artifact.byte_size
        or artifact.byte_size <= 0
    ):
        raise HTTPException(409, "Artifact is not available with a matching clean scan")
    storage = build_artifact_storage(settings)
    if storage is None:
        raise HTTPException(503, "Private artifact storage is unavailable")
    try:
        receipt = storage.head_private(
            org_id=org_id, workspace_id=workspace_id,
            artifact_id=artifact_id, object_version=artifact.object_version,
        )
        validate_private_object_receipt(
            receipt,
            expected_object_key=artifact.object_key,
            expected_sha256=artifact.sha256,
            expected_byte_size=artifact.byte_size,
        )
        content = storage.read_private(
            org_id=org_id, workspace_id=workspace_id,
            artifact_id=artifact_id, object_version=artifact.object_version,
        )
        if (
            not isinstance(content, bytes)
            or len(content) != artifact.byte_size
            or hashlib.sha256(content).hexdigest() != artifact.sha256
        ):
            raise ValueError("stored artifact bytes do not match clean scan evidence")
    except Exception:
        raise HTTPException(503, "Artifact integrity verification failed") from None
    response = Response(
        content=content,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(artifact.original_filename, safe='')}",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
    return response


@app.post("/v1/orgs/{org_id}/workspaces/{workspace_id}/artifacts/{artifact_id}/delete", status_code=202)
def request_artifact_deletion(
    org_id: str,
    workspace_id: str,
    artifact_id: str,
    approval_id: str,
    request_key: str,
    db: Session = Depends(get_db),
    p: Principal = Depends(get_principal),
):
    """Request exact-version deletion; the approval and outbox action share a transaction."""
    require_membership(org_id, p, db)
    require_workspace_access(org_id, workspace_id, p, db)
    try:
        event = enqueue_artifact_operation(
            db,
            org_id=org_id,
            workspace_id=workspace_id,
            artifact_id=artifact_id,
            operation="delete",
            request_key=request_key,
            approval_id=approval_id,
            actor_user_id=p.user.id,
        )
        db.commit()
    except ArtifactOperationError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    except Exception:
        db.rollback()
        raise HTTPException(503, "Artifact deletion could not be safely queued") from None
    return {"artifact_id": artifact_id, "status": "deleting", "outbox_event_id": event.id}


# Founder-governed durable LLM Council waves.
from app.council_routes import router as council_router
app.include_router(council_router)


from app.deletion_governance import router as deletion_governance_router
app.include_router(deletion_governance_router)
