import pytest

from app.outbox_handlers import consume_internal_operational_alert_event
from app.outbox_service import OutboxMessage


def _message(payload=None):
    return OutboxMessage(
        id="event-1",
        org_id="org-1",
        workspace_id="workspace-1",
        event_type="operations.alert.lifecycle",
        schema_version=1,
        aggregate_type="operational_alert",
        aggregate_id="alert-1",
        idempotency_key="operational-alert:alert-1:created:20261129T000000",
        payload=payload if payload is not None else {
            "alert_id": "alert-1",
            "source": "outbox",
            "alert_key": "pending_age_exceeded",
            "status": "active",
            "transition": "created",
        },
        attempts=1,
    )


def test_internal_alert_lifecycle_handler_accepts_only_committed_alert_events():
    assert consume_internal_operational_alert_event(_message()) is None


@pytest.mark.parametrize("payload", [
    {},
    {"alert_id": "other", "source": "outbox", "alert_key": "pending_age_exceeded", "status": "active", "transition": "created"},
    {"alert_id": "alert-1", "source": "provider", "alert_key": "pending_age_exceeded", "status": "active", "transition": "created"},
    {"alert_id": "alert-1", "source": "outbox", "alert_key": "unknown", "status": "active", "transition": "created"},
    {"alert_id": "alert-1", "source": "outbox", "alert_key": "pending_age_exceeded", "status": "sent", "transition": "created"},
    {"alert_id": "alert-1", "source": "outbox", "alert_key": "pending_age_exceeded", "status": "active", "transition": "sent"},
])
def test_internal_alert_lifecycle_handler_rejects_untrusted_event_shape(payload):
    with pytest.raises(ValueError):
        consume_internal_operational_alert_event(_message(payload))


def test_internal_alert_lifecycle_sink_is_registered_without_external_delivery():
    from app.outbox_handlers import OUTBOX_HANDLERS

    assert OUTBOX_HANDLERS["operations.alert.lifecycle"] is consume_internal_operational_alert_event
