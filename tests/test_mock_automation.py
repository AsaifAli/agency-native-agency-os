from app.integrations.mock_automation import MockAutomationProvider
from tests.test_n8n_webhook import message


def test_mock_automation_receiver_is_idempotent_and_persists_only_minimized_event():
    receiver = MockAutomationProvider()
    event = message()
    first = receiver.deliver(event)
    second = receiver.deliver(event)

    assert first == second
    assert first.provider == "mock_automation"
    assert first.accepted is True
    serialized = str(receiver.received_events())
    assert "private@example.com" not in serialized
    assert "must never be forwarded" not in serialized


def test_mock_automation_receiver_rejects_same_key_with_different_event():
    from dataclasses import replace

    receiver = MockAutomationProvider()
    receiver.deliver(message())
    changed = message(payload={
        "lead_id": "lead-1",
        "source": "agency_website",
        "submission_id": "submission_1234567890",
        "enquiry": "changed",
    })
    # The minimized envelope intentionally discards non-allowlisted fields;
    # only a changed field within the contract is a true idempotency conflict.
    changed = replace(changed, aggregate_id="lead-2")
    import pytest
    with pytest.raises(ValueError, match="different event"):
        receiver.deliver(changed)
