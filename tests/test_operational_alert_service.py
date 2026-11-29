from datetime import datetime, timezone

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.operations_models import OperationalAlert
from app.operational_alert_service import sync_outbox_alerts


def _session():
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("PRAGMA foreign_keys=ON"))
        connection.execute(text("CREATE TABLE users (id VARCHAR(36) PRIMARY KEY)"))
        connection.execute(text(
            "CREATE TABLE workspaces (id VARCHAR(36) PRIMARY KEY, "
            "org_id VARCHAR(36) NOT NULL, UNIQUE(org_id, id))"
        ))
        connection.execute(text("INSERT INTO users (id) VALUES ('u1')"))
        connection.execute(text(
            "INSERT INTO workspaces (id, org_id) VALUES ('w1', 'o1')"
        ))
    OperationalAlert.__table__.create(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    return engine, factory(), "o1", "w1"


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
    engine, db, org_id, workspace_id = _session()
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    try:
        first = sync_outbox_alerts(
            db, org_id=org_id, workspace_id=workspace_id,
            summary=_summary("pending_age_exceeded", "expired_leases_detected"),
            now=now,
        )
        db.commit()
        assert first == {"created": 2, "updated": 0, "resolved": 0}

        second = sync_outbox_alerts(
            db, org_id=org_id, workspace_id=workspace_id,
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
        OperationalAlert.__table__.drop(engine)
        engine.dispose()


def test_outbox_alert_reopens_after_resolution_without_duplicate_row():
    engine, db, org_id, workspace_id = _session()
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    try:
        sync_outbox_alerts(
            db, org_id=org_id, workspace_id=workspace_id,
            summary=_summary("dead_letter_threshold_exceeded"), now=now,
        )
        db.commit()
        sync_outbox_alerts(
            db, org_id=org_id, workspace_id=workspace_id,
            summary=_summary(), now=now.replace(minute=1),
        )
        db.commit()
        sync_outbox_alerts(
            db, org_id=org_id, workspace_id=workspace_id,
            summary=_summary("dead_letter_threshold_exceeded"), now=now.replace(minute=2),
        )
        db.commit()

        rows = db.query(OperationalAlert).filter_by(
            org_id=org_id, workspace_id=workspace_id,
        ).all()
        assert len(rows) == 1
        assert rows[0].status == "active"
        assert rows[0].occurrence_count == 2
        assert rows[0].resolved_at is None
    finally:
        db.close()
        OperationalAlert.__table__.drop(engine)
        engine.dispose()


def test_outbox_alert_sync_rejects_unknown_alert_keys_without_mutation():
    engine, db, org_id, workspace_id = _session()
    try:
        try:
            sync_outbox_alerts(
                db, org_id=org_id, workspace_id=workspace_id,
                summary=_summary("untrusted_key"),
            )
            raise AssertionError("unknown alert key accepted")
        except ValueError:
            db.rollback()
        assert db.query(OperationalAlert).count() == 0
    finally:
        db.close()
        OperationalAlert.__table__.drop(engine)
        engine.dispose()


def test_reopening_alert_preserves_previous_acknowledgement_as_history():
    engine, db, org_id, workspace_id = _session()
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    try:
        sync_outbox_alerts(
            db, org_id=org_id, workspace_id=workspace_id,
            summary=_summary("expired_leases_detected"), now=now,
        )
        db.commit()
        row = db.query(OperationalAlert).one()
        row.status = "acknowledged"
        row.acknowledged_by_user_id = "u1"
        row.acknowledged_at = now
        db.commit()

        sync_outbox_alerts(
            db, org_id=org_id, workspace_id=workspace_id,
            summary=_summary(), now=now.replace(minute=1),
        )
        db.commit()
        sync_outbox_alerts(
            db, org_id=org_id, workspace_id=workspace_id,
            summary=_summary("expired_leases_detected"), now=now.replace(minute=2),
        )
        db.commit()

        row = db.query(OperationalAlert).one()
        assert row.status == "active"
        assert row.acknowledged_by_user_id == "u1"
        assert row.acknowledged_at == now
        assert row.resolved_at is None
    finally:
        db.close()
        OperationalAlert.__table__.drop(engine)
        engine.dispose()
