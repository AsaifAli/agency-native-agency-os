"""Narrow access helpers for the shared, pre-provisioned user identity directory."""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.models import User


def _lookup(db: Session, function: str, **params) -> User | None:
    # Function names are internal constants, never caller-controlled.
    statement = text(
        "SELECT id, email, display_name, active, oidc_issuer, oidc_subject "
        f"FROM agency_os_private.{function}("
        + ", ".join(f":{name}" for name in params)
        + ")"
    )
    return db.query(User).from_statement(statement).params(**params).first()


def get_user_by_email(db: Session, email: str, *, for_update: bool = False) -> User | None:
    normalized = email.strip().lower()
    if db.get_bind().dialect.name == "postgresql":
        function = "lock_user_by_email" if for_update else "lookup_user_by_email"
        return _lookup(db, function, email=normalized)
    query = db.query(User).filter(User.email == normalized)
    if for_update:
        query = query.with_for_update()
    return query.first()


def get_user_by_id(db: Session, user_id: str) -> User | None:
    if db.get_bind().dialect.name == "postgresql":
        return _lookup(db, "lookup_active_user_by_id", user_id=user_id)
    return db.query(User).filter(User.id == user_id, User.active.is_(True)).first()


def get_user_by_oidc_subject(db: Session, issuer: str, subject: str) -> User | None:
    if db.get_bind().dialect.name == "postgresql":
        return _lookup(
            db, "lookup_user_by_oidc_subject", issuer=issuer, subject=subject
        )
    return db.query(User).filter_by(oidc_issuer=issuer, oidc_subject=subject).first()


def bind_user_oidc_identity(db: Session, user: User, issuer: str, subject: str) -> bool:
    """Bind a locked, pre-provisioned identity without granting table UPDATE."""
    if db.get_bind().dialect.name == "postgresql":
        bound = db.execute(
            text("SELECT agency_os_private.bind_user_oidc_identity(:user_id, :issuer, :subject)"),
            {"user_id": user.id, "issuer": issuer, "subject": subject},
        ).scalar_one()
        if bound:
            set_committed_value(user, "oidc_issuer", issuer)
            set_committed_value(user, "oidc_subject", subject)
        return bool(bound)

    user.oidc_issuer = issuer
    user.oidc_subject = subject
    db.flush()
    return True
