from datetime import datetime, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.models import Organization, User, Workspace
import app.operations_models  # noqa: F401
from app.operations_models import OperationalAlert
from app.operational_alert_service import sync_outbox_alerts


def _session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    db = factory()
    org = Organization(name="Test")
    user = User(email="founder@example.test", display_name="Founder")
    db.add_all([org, user])
    db.flush()
    workspace = Workspace(org_id=org.id, name="Operations")
    db.add(workspace)
    db.commit()
    return engine, db, org, workspace, user


def _summary(*alerts):
    return {
        "alerts": list(alerts),
        "oldest_pending_age_seconds": 1200,
        "expired_leases": 2,
        "exhausted_pending": 1,
        "counts": {
            "pending": 3,
            "processing": 2,
            "published": 8,
            "dead_letter": 1,
        },
    }


def test_outbox_alert_sync_is_deduplicated_and_increments_occurrences():
    engine, db, org, workspace, _ = _session()
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    try:
        first = sync_outbox_alerts(
            db, org_id=org.id, workspace_id=workspace.id,
            summary=_summary("pending_age_exceeded", "expired_leases_detected"),
            now=now,
        )
        db.commit()
        assert first == {"created": 2, "updated": 0, "resolved": 0}

        second = sync_outbox_alerts(
            db, org_id=org.id, workspace_id=workspace.id,
            summary=_summary("pending_age_exceeded"),
            now=now.replace(minute=5),
        )
        db.commit()

        rows = db.query(OperationalAlert).order_by(OperationalAlert.alert_key).all()
        assert len(rows) == 2
        pending = next(row for row in rows if row.alert_key == "pending_age_exceeded")
        expired = next(row for row in rows if row.alert_key == "expired_leases_detected")
        assert pending.occurrence_count == 2
        assert pending.status == "active"
        assert expired.status == "resolved"
        assert second == {"created": 0, "updated": 1, "resolved": 1}
    finally:
        db.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_outbox_alert_reopens_after_resolution_without_duplicate_row():
    engine, db, org, workspace, _ = _session()
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    try:
        sync_outbox_alerts(
            db, org_id=org.id, workspace_id=workspace.id,
            summary=_summary("dead_letter_threshold_exceeded"), now=now,
        )
        db.commit()
        sync_outbox_alerts(
            db, org_id=org.id, workspace_id=workspace.id,
            summary=_summary(), now=now.replace(minute=1),
        )
        db.commit()
        sync_outbox_alerts(
            db, org_id=org.id, workspace_id=workspace.id,
            summary=_summary("dead_letter_threshold_exceeded"), now=now.replace(minute=2),
        )
        db.commit()

        rows = db.query(OperationalAlert).filter_by(
            org_id=org.id, workspace_id=workspace.id,
        ).all()
        assert len(rows) == 1
        assert rows[0].status == "active"
        assert rows[0].occurrence_count == 2
        assert rows[0].resolved_at is None
    finally:
        db.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_outbox_alert_sync_rejects_unknown_alert_keys_without_mutation():
    engine, db, org, workspace, _ = _session()
    try:
        try:
            sync_outbox_alerts(
                db, org_id=org.id, workspace_id=workspace.id,
                summary=_summary("untrusted_key"),
            )
            raise AssertionError("unknown alert key accepted")
        except ValueError:
            db.rollback()
        assert db.query(OperationalAlert).count() == 0
    finally:
        db.close()
        Base.metadata.drop_all(engine)
        engine.dispose()
