from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import jwt
from fastapi import Cookie, Depends, Header, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.config import settings
from app.db import get_db, set_rls_context
from app.models import User, Membership, FounderAuthority, Role, Workspace, WorkspaceGrant
from app.browser_sessions import authenticate_browser_session
from app.jwt_keys import decode_jwt, encode_jwt
from app.user_identity import get_user_by_email, get_user_by_id

@dataclass
class Principal:
    user: User

def _decode_token(token: str) -> str:
    if settings.dev_auth_enabled and settings.app_env != "production" and token.startswith("dev:"):
        return token[4:].lower()
    if settings.app_env == "production" and (
        settings.jwt_secret == "unsafe-development-secret-change-me" or len(settings.jwt_secret) < 32
    ):
        raise HTTPException(503, "Production JWT signing secret is not securely configured")
    try:
        claims = decode_jwt(
            token, issuer=settings.jwt_issuer, audience="agency-os-api",
            options={"require": ["sub", "iss", "aud", "exp", "iat"]},
            leeway=30,
        )
        return str(claims["sub"]).lower()
    except jwt.PyJWTError:
        raise HTTPException(401, "Invalid or expired bearer token")

def _is_development_access_token(token: str) -> bool:
    if not settings.dev_auth_enabled or settings.app_env == "production":
        return False
    try:
        claims = decode_jwt(
            token, issuer=settings.jwt_issuer, audience="agency-os-api",
            options={"require": ["sub", "iss", "aud", "exp", "iat", "token_use"]},
            leeway=30,
        )
        return claims.get("token_use") == "development"
    except jwt.PyJWTError:
        return False


def get_principal(
    authorization: str | None = Header(default=None),
    session_cookie: str | None = Cookie(default=None, alias=settings.oidc_session_cookie_name),
    db: Session = Depends(get_db),
) -> Principal:
    if authorization and authorization.startswith("Bearer "):
        token = authorization.removeprefix("Bearer ").strip()
        if settings.dev_auth_enabled and settings.app_env != "production" and token.startswith("dev:"):
            email = _decode_token(token)
            user = get_user_by_email(db, email)
            if user is not None and not user.active:
                user = None
        elif _is_development_access_token(token):
            # Only tokens explicitly marked by the dev-token endpoint bypass the
            # persistent browser-session ledger. Production never accepts this.
            email = _decode_token(token)
            user = get_user_by_email(db, email)
            if user is not None and not user.active:
                user = None
        else:
            browser_session = authenticate_browser_session(db, token)
            user = get_user_by_id(db, browser_session.user_id)
            if user is not None and user.email.lower() != _decode_token(token):
                user = None
    elif session_cookie:
        browser_session = authenticate_browser_session(db, session_cookie)
        user = get_user_by_id(db, browser_session.user_id)
        if user is not None and user.email.lower() != _decode_token(session_cookie):
            user = None
    else:
        raise HTTPException(401, "Authenticated session required")
    if not user:
        raise HTTPException(401, "Unknown, inactive, or revoked user session")
    set_rls_context(db, user_id=user.id)
    return Principal(user=user)

def require_membership(org_id: str, principal: Principal, db: Session) -> Role:
    membership = db.query(Membership).filter_by(org_id=org_id, user_id=principal.user.id).first()
    if not membership:
        # Avoid disclosing whether an organization exists to non-members.
        raise HTTPException(404, "Organization not found")
    return membership.role

def require_workspace_access(
    org_id: str, workspace_id: str, principal: Principal, db: Session
) -> Workspace:
    """Require active organization membership and an active exact-workspace grant.

    Return a uniform 404 for missing membership, workspace, or grant so callers
    cannot use this boundary to enumerate another organization's workspaces.
    Organization roles remain a separate permission check.
    """
    if not principal.user.active:
        raise HTTPException(404, "Workspace not found")
    membership = db.query(Membership.id).filter_by(
        org_id=org_id, user_id=principal.user.id
    ).first()
    if membership is None:
        raise HTTPException(404, "Workspace not found")
    workspace = (
        db.query(Workspace)
        .join(
            WorkspaceGrant,
            (WorkspaceGrant.org_id == Workspace.org_id)
            & (WorkspaceGrant.workspace_id == Workspace.id),
        )
        .filter(
            Workspace.org_id == org_id,
            Workspace.id == workspace_id,
            WorkspaceGrant.user_id == principal.user.id,
            WorkspaceGrant.revoked_at.is_(None),
        )
        .first()
    )
    if workspace is None:
        raise HTTPException(404, "Workspace not found")
    return workspace


def require_workspace_access_from_context(
    org_id: str, workspace_id: str, db: Session
) -> Workspace:
    """Route-helper variant using the identity established by get_principal()."""
    context = db.info.get("agency_os_rls_context") or {}
    user_id = context.get("user_id")
    if not user_id:
        raise HTTPException(401, "Authenticated session required")
    user = get_user_by_id(db, user_id)
    if user is None or not user.active:
        raise HTTPException(401, "Authenticated session required")
    return require_workspace_access(org_id, workspace_id, Principal(user), db)


def require_role(role: Role, allowed: set[Role]):
    if role not in allowed:
        raise HTTPException(403, "Insufficient organization role")

def issue_access_token(email: str, ttl_seconds: int = 1800) -> str:
    now = datetime.now(timezone.utc)
    return encode_jwt(
        {"sub": email.lower(), "iss": settings.jwt_issuer, "aud": "agency-os-api",
         "iat": now, "exp": now + timedelta(seconds=ttl_seconds),
         "token_use": "development"}
    )


def has_founder_authority(db: Session, org_id: str, user_id: str) -> bool:
    """Verify the authenticated user's explicit founder grant without table access.

    PostgreSQL owns the grant lookup behind a fixed-search-path SECURITY
    DEFINER predicate. The function binds the actor to the transaction-local
    authenticated user and also requires an active user and org membership.
    """
    user = get_user_by_id(db, user_id)
    if user is None or not user.active:
        return False
    if db.get_bind().dialect.name != "postgresql":
        # SQLite is used for local development and fast unit tests only. It
        # cannot provide the PostgreSQL SECURITY DEFINER boundary.
        return (
            db.query(FounderAuthority.id)
            .join(
                Membership,
                (Membership.user_id == FounderAuthority.user_id)
                & (Membership.org_id == FounderAuthority.org_id),
            )
            .filter(
                FounderAuthority.org_id == org_id,
                FounderAuthority.user_id == user_id,
                FounderAuthority.active.is_(True),
            )
            .first()
            is not None
        )
    return db.execute(
        text(
            "SELECT agency_os_private.user_has_founder_authority("
            ":org_id, :user_id)"
        ),
        {"org_id": org_id, "user_id": user_id},
    ).scalar_one() is True


def require_founder_authority(db: Session, org_id: str, user_id: str) -> None:
    """Require an explicit founder grant; Role.owner is deliberately insufficient."""
    if not has_founder_authority(db, org_id, user_id):
        raise HTTPException(403, "Explicit founder authority is required")
