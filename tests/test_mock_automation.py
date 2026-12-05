from dataclasses import replace

import pytest

from app.integrations.mock_automation import MockAutomationProvider
from app.outbox_service import OutboxMessage


def _message(**overrides):
    values = {
        "id": "event-123",
        "org_id": "org-1",
        "workspace_id": "workspace-1",
        "event_type": "revenue.website_lead_received",
        "schema_version": 1,
        "aggregate_type": "lead",
        "aggregate_id": "lead-1",
        "idempotency_key": "website-lead:submission_1234567890",
        "payload": {
            "lead_id": "lead-1",
            "source": "agency_website",
            "submission_id": "submission_1234567890",
            "email": "private@example.com",
            "enquiry": "must never be forwarded",
        },
        "attempts": 1,
    }
    values.update(overrides)
    return OutboxMessage(**values)


def test_mock_automation_receiver_is_idempotent_and_persists_only_minimized_event():
    receiver = MockAutomationProvider()
    event = _message()
    first = receiver.deliver(event)
    second = receiver.deliver(event)

    assert first == second
    assert first.provider == "mock_automation"
    assert first.accepted is True
    serialized = str(receiver.received_events())
    assert "private@example.com" not in serialized
    assert "must never be forwarded" not in serialized


def test_mock_automation_receiver_rejects_same_key_with_different_event():
    receiver = MockAutomationProvider()
    receiver.deliver(_message())
    changed = replace(_message(), id="event-456")

    with pytest.raises(ValueError, match="different event"):
        receiver.deliver(changed)
